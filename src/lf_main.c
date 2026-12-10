#include "lf_start.h"

#include <assert.h>
#include <stdint.h>
#include <stdio.h>

#include <zephyr/kernel.h>

#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/watchdog.h>

#include <zephyr/net/net_core.h>
#include <zephyr/net/hostname.h>
#include <zephyr/net/net_if.h>
#include <zephyr/net/net_ip.h>
#include <zephyr/net/net_mgmt.h>
#include <zephyr/net/ethernet.h>
#include <zephyr/net/ethernet_mgmt.h>
#include <zephyr/net/socket.h>

#include <zephyr/sys/byteorder.h>
#include <string.h>

#include <zephyr/task_wdt/task_wdt.h>
#include <zephyr/random/random.h>
#include <zephyr/sys/reboot.h>
#include <zephyr/fatal_types.h>

#include <zephyr/logging/log.h>
#if defined(CONFIG_LOG_BACKEND_NET) // not with logging=OFF (no log subsystem, see scripts/benchmark_config.py)
#include <zephyr/logging/log_backend.h>
#include <zephyr/logging/log_backend_net.h>
#endif

#include "lf_start.h"
#include "reactor-uc/clock_synchronization.h"
#include "remote_stop.h"

#include <zephyr/net/net_context.h>
#include <zephyr/net/net_pkt.h>

#define IS_MAIN_C
#include "main.h"
#include "benchmark.h"
#include "lamps.h"

LOG_MODULE_REGISTER(BENCHMARK);

// #include "lamps.c"
// #include "benchmark.c"

// Never fed (see below): resets the board TIMEOUT_SEC after boot at the latest, so it covers startup (up to ≈ 70 s at
// n ≈ 118) + the longest run (FullyConnected to_all: 1000 rounds of up to 650 ms) + the upload.
// Fixed upper limit of every run (the task watchdog is never fed). Runs end through their LF @timeout (build key
// timeout) or a remote stop long before; this only resets a board that hangs. run_benchmarks.py: WATCHDOG_S.
static const uint32_t TIMEOUT_SEC = 3600; // 3600s = 60 min

#if defined(CONFIG_COAP)
#include <zephyr/net/coap.h>
// Initial ACK timeout of confirmable CoAP requests (federated messages and the measurement upload). Zephyr's
// default of 2 s (Kconfig allows >= 1 s only) is meant for unknown networks. On the Lighthouse LAN, one hop of
// LatencyChain (one-way, incl. LF processing) took 5 ms median and 12.4 ms at most, so a request/ACK round trip
// stays below ~25 ms. 30 ms (randomized to 30..45 ms) is above that, and a lost message costs 30..45 ms instead of
// 2..3 s. A peer is declared lost after 5 transmissions (31..46.5 x the timeout).
// But a hub that many peers talk to at once answers much later: the Metronome conductor (118 peers) handled ~130
// requests/s (~2 ms CPU each), so with 30 ms the beats sent every message 3.4 times on average (2.4 retransmissions)
// and tripled the hub's load. 100 ms (randomized to 100..150 ms) covers a queue of ~50 requests at the hub; a lost
// message costs 100..150 ms, a peer is declared lost after 3.1..4.7 s. Override with -DCOAP_ACK_TIMEOUT_MS=<ms>.
#ifndef COAP_ACK_TIMEOUT_MS
#define COAP_ACK_TIMEOUT_MS 100
#endif

static void init_coap_transmission_parameters(void) {
    struct coap_transmission_parameters params = coap_get_transmission_parameters();
    params.ack_timeout = COAP_ACK_TIMEOUT_MS;
    coap_set_transmission_parameters(&params);
}
#endif

static const struct device *const wdt = DEVICE_DT_GET(DT_ALIAS(watchdog0));

static struct net_mgmt_event_callback lnk_cb;
static K_SEM_DEFINE(eth_link_sem, 0, 1);

// Overrides Zephyr's __weak _exit() implementation
// Fatal errors from Zephyr are caught in reactor-uc zephyr platform and call exit
FUNC_NORETURN void _exit(int status) {
    printk("Application exited with status: %d\n", status);
    // exit() is also reached from interrupt context, e.g. reactor-uc's k_sys_fatal_error_handler runs in the
    // fault/SVC exception, where the thread cannot sleep: busy-wait there instead.
    if (k_is_in_isr()) {
        k_busy_wait(1000 * USEC_PER_MSEC);
    } else {
        k_msleep(1000);
    }
    sys_reboot(SYS_REBOOT_COLD);
    CODE_UNREACHABLE;
}

static int init(void);

#if defined(CONFIG_THREAD_ANALYZER)
#include <zephyr/debug/thread_analyzer.h>
#endif

#if defined(CONFIG_NET_STATISTICS_USER_API) && !defined(BENCHMARK_QUIET)
#include <zephyr/net/net_stats.h>
#include <zephyr/net/net_pkt.h>

// Network diagnostics after the run (printed only, so not with logging=OFF) (see prj.conf): did the stack drop packets, and did a packet or buffer pool run
// empty? Compare `sent` of one federate with `recv` of its peers to see frames lost on the way.
static void print_net_diagnostics(void) {
    struct net_stats st;
    if (net_mgmt(NET_REQUEST_STATS_GET_ALL, NULL, &st, sizeof(st)) == 0) {
        printf("NET: ipv4 recv=%u sent=%u drop=%u; udp recv=%u sent=%u drop=%u chkerr=%u; processing_error=%u\n",
               st.ipv4.recv, st.ipv4.sent, st.ipv4.drop, st.udp.recv, st.udp.sent, st.udp.drop, st.udp.chkerr,
               st.processing_error);
        printf("NET: bytes recv=%u sent=%u; ip_errors proto=%u chk=%u\n", (unsigned)st.bytes.received,
               (unsigned)st.bytes.sent,
               st.ip_errors.protoerr, st.ip_errors.chkerr);
    }
    struct k_mem_slab *rx, *tx;
    struct net_buf_pool *rx_data, *tx_data;
    net_pkt_get_info(&rx, &tx, &rx_data, &tx_data);
    printf("NET: max used: rx pkts %u/%u, tx pkts %u/%u, rx bufs %u/%u, tx bufs %u/%u\n",
           (unsigned)k_mem_slab_max_used_get(rx), (unsigned)rx->info.num_blocks,
           (unsigned)k_mem_slab_max_used_get(tx), (unsigned)tx->info.num_blocks, rx_data->max_used,
           rx_data->pool_size, tx_data->max_used, tx_data->pool_size);
}
#endif

// Diagnostics for debugging only (off in the benchmark runs, where it would add log traffic and preempt the runtime
// every period; the CoAP totals and the CPU time are uploaded in the runtime record instead): every
// NET_MONITOR_PERIOD_MS, print the current and maximum use of the network packet/buffer pools, the stack's drop
// counters, the CoAP channel summary (COAPMON lines, see CoapUdpIpChannel_log_summary) and CLKMON. The thread is
// cooperative with the highest priority, so it still reports when the runtime (main thread, priority 0) or the network
// threads hog the CPU. E.g. 1000 to enable.
#ifndef NET_MONITOR_PERIOD_MS
#define NET_MONITOR_PERIOD_MS 0
#endif

#if NET_MONITOR_PERIOD_MS > 0
#include <zephyr/net/net_pkt.h>
#if defined(CONFIG_NET_STATISTICS_USER_API)
#include <zephyr/net/net_stats.h>
#endif

// Defined by reactor-uc's Zephyr CoAP channel if COAP_UDP_IP_CHANNEL_STATS is set.
void CoapUdpIpChannel_log_summary(void) __attribute__((weak));

// Drift check of the kernel cycle counter (backlog: "Clock drift ... SysTick hypothesis"). reactor-uc's Zephyr platform
// reads its physical time from k_cycle_get_64(), which on the RP2040 is the 24-bit Cortex-M SysTick extended in
// software (cortex_m_systick.c); cycles can get lost when the counter is reprogrammed or a wrap is missed. The RP2040
// TIMER is a 64-bit 1 MHz counter in hardware (clk_ref = 12 MHz crystal / 12, the tick generator started by Zephyr's
// clock driver), so it cannot lose time. CLKMON prints how far the kernel's time is behind (negative) or ahead of it.
// The raw registers are read here (no counter driver). Since the TIMER is the system timer
// (patches/zephyr-rpi-pico-system-timer.patch), the kernel time is the TIMER and CLKMON must show diff = 0; with the
// SysTick as system timer it shows the loss.
#if DT_NODE_HAS_COMPAT(DT_NODELABEL(timer), raspberrypi_pico_timer)
#define CLKMON 1
#define CLKMON_TIMERAWH (*(volatile uint32_t *)(DT_REG_ADDR(DT_NODELABEL(timer)) + 0x24))
#define CLKMON_TIMERAWL (*(volatile uint32_t *)(DT_REG_ADDR(DT_NODELABEL(timer)) + 0x28))

// The raw registers are not latched: read high, low, high and retry if the low word wrapped in between.
static uint64_t clkmon_timer_us(void) {
    uint32_t hi, lo, hi2;
    do {
        hi = CLKMON_TIMERAWH;
        lo = CLKMON_TIMERAWL;
        hi2 = CLKMON_TIMERAWH;
    } while (hi != hi2);
    return ((uint64_t)hi << 32) | lo;
}

static uint64_t clkmon_timer0_us, clkmon_kernel0_ns;
static uint64_t clkmon_last_timer_us;
static int64_t clkmon_last_diff_ns;

// Samples both clocks back to back (interrupts locked, so the pair is taken at the same instant within ~1 us).
static void clkmon_sample(uint64_t *timer_us, uint64_t *kernel_ns) {
    unsigned int key = irq_lock();
    *kernel_ns = k_cyc_to_ns_floor64(k_cycle_get_64());
    *timer_us = clkmon_timer_us();
    irq_unlock(key);
}

static void clkmon_init(void) {
    clkmon_sample(&clkmon_timer0_us, &clkmon_kernel0_ns);
    clkmon_last_timer_us = clkmon_timer0_us;
    clkmon_last_diff_ns = 0;
}

// diff = elapsed kernel time - elapsed TIMER time since clkmon_init(); ppm over the whole time and the last interval.
static void clkmon_print(const char *what) {
    uint64_t timer_us, kernel_ns;
    clkmon_sample(&timer_us, &kernel_ns);
    int64_t elapsed_ns = (int64_t)(timer_us - clkmon_timer0_us) * 1000;
    int64_t diff_ns = (int64_t)(kernel_ns - clkmon_kernel0_ns) - elapsed_ns;
    int64_t interval_ns = (int64_t)(timer_us - clkmon_last_timer_us) * 1000;
    int64_t ppm_total = elapsed_ns > 0 ? diff_ns * 1000000 / elapsed_ns : 0;
    int64_t ppm_last = interval_ns > 0 ? (diff_ns - clkmon_last_diff_ns) * 1000000 / interval_ns : 0;
    printk("CLKMON %s timer=%llu us kernel=%llu us diff=%lld us ppm total=%lld last=%lld\n", what,
           (unsigned long long)timer_us, (unsigned long long)(kernel_ns / 1000), (long long)(diff_ns / 1000),
           (long long)ppm_total, (long long)ppm_last);
    clkmon_last_timer_us = timer_us;
    clkmon_last_diff_ns = diff_ns;
}
#endif

#define NET_MONITOR_STACK_SIZE 1536
static K_THREAD_STACK_DEFINE(net_monitor_stack, NET_MONITOR_STACK_SIZE);
static struct k_thread net_monitor_thread;

static void net_monitor(void *p1, void *p2, void *p3) {
    (void)p1;
    (void)p2;
    (void)p3;
    struct k_mem_slab *rx, *tx;
    struct net_buf_pool *rx_data, *tx_data;
    net_pkt_get_info(&rx, &tx, &rx_data, &tx_data);
    while (true) {
        k_msleep(NET_MONITOR_PERIOD_MS);
        int64_t now = k_uptime_get();
#if defined(CONFIG_NET_BUF_POOL_USAGE)
        uint32_t rx_bufs_used = rx_data->buf_count - (uint32_t)atomic_get(&rx_data->avail_count);
        uint32_t tx_bufs_used = tx_data->buf_count - (uint32_t)atomic_get(&tx_data->avail_count);
#else
        uint32_t rx_bufs_used = 0, tx_bufs_used = 0;
#endif
        printk("NETMON t=%lld ms: used now/max: rx pkts %u/%u tx pkts %u/%u rx bufs %u/%u tx bufs %u/%u\n",
               (long long)now, (unsigned)k_mem_slab_num_used_get(rx), (unsigned)k_mem_slab_max_used_get(rx),
               (unsigned)k_mem_slab_num_used_get(tx), (unsigned)k_mem_slab_max_used_get(tx), rx_bufs_used,
#if defined(CONFIG_NET_BUF_POOL_USAGE)
               (unsigned)rx_data->max_used, tx_bufs_used, (unsigned)tx_data->max_used);
#else
               0u, tx_bufs_used, 0u);
#endif
#if defined(CONFIG_NET_STATISTICS_USER_API)
        struct net_stats st;
        if (net_mgmt(NET_REQUEST_STATS_GET_ALL, NULL, &st, sizeof(st)) == 0) {
            printk("NETMON t=%lld ms: ipv4 recv=%u drop=%u udp recv=%u drop=%u processing_error=%u\n", (long long)now,
                   st.ipv4.recv, st.ipv4.drop, st.udp.recv, st.udp.drop, st.processing_error);
        }
#endif
        if (CoapUdpIpChannel_log_summary != NULL) {
            CoapUdpIpChannel_log_summary();
        }
#if defined(CLKMON)
        clkmon_print("t");
#endif
    }
}

static void start_net_monitor(void) {
    k_thread_create(&net_monitor_thread, net_monitor_stack, K_THREAD_STACK_SIZEOF(net_monitor_stack), net_monitor,
                    NULL, NULL, NULL, K_HIGHEST_THREAD_PRIO, 0, K_NO_WAIT);
    k_thread_name_set(&net_monitor_thread, "net_monitor");
}
#endif

// Remote stop (see remote_stop.h): a UDP packet with REMOTE_STOP_MAGIC to REMOTE_STOP_PORT. The callback runs in
// the network receive thread, so the listener needs no thread or stack of its own, only a net_context (and its
// connection handler, see NET_MAX_CONTEXTS/NET_MAX_CONN in prj.conf).
static struct net_context *remote_stop_ctx;
static struct k_timer remote_stop_timer;

// Runs in the system clock interrupt: the shutdown did not finish in time (e.g. a neighbor is gone already).
static void remote_stop_timeout(struct k_timer *timer) {
    (void)timer;
    sys_reboot(SYS_REBOOT_COLD); // reboot into linc-boot bootloader
}

static void remote_stop_received(struct net_context *ctx, struct net_pkt *pkt, union net_ip_header *ip_hdr,
                                 union net_proto_header *proto_hdr, int status, void *user_data) {
    (void)ctx;
    (void)ip_hdr;
    (void)proto_hdr;
    (void)status;
    (void)user_data;
    if (pkt == NULL) {
        return;
    }
    // The cursor is at the UDP payload (as for sockets).
    char payload[sizeof(REMOTE_STOP_MAGIC) - 1];
    bool valid = net_pkt_remaining_data(pkt) == sizeof(payload) && net_pkt_read(pkt, payload, sizeof(payload)) == 0 &&
                 memcmp(payload, REMOTE_STOP_MAGIC, sizeof(payload)) == 0;
    net_pkt_unref(pkt);
    if (!valid) {
        return;
    }
    switch (remote_stop_request()) {
    case REMOTE_STOP_NOT_STARTED:
        printk("Remote stop before the startup: rebooting\n");
        sys_reboot(SYS_REBOOT_COLD); // nothing recorded yet, nothing to upload
        break;
    case REMOTE_STOP_SCHEDULED:
        printk("Remote stop: shutdown requested, reboot in %d s at the latest\n", REMOTE_STOP_TIMEOUT_S);
        k_timer_start(&remote_stop_timer, K_SECONDS(REMOTE_STOP_TIMEOUT_S), K_NO_WAIT);
        break;
    case REMOTE_STOP_IGNORED:
        break;
    }
}

static void start_remote_stop_listener(void) {
    k_timer_init(&remote_stop_timer, remote_stop_timeout, NULL);
    struct net_sockaddr_in addr = {
        .sin_family = NET_AF_INET,
        .sin_port = net_htons(REMOTE_STOP_PORT),
        .sin_addr = {.s_addr = NET_INADDR_ANY},
    };
    int ret = net_context_get(NET_AF_INET, NET_SOCK_DGRAM, NET_IPPROTO_UDP, &remote_stop_ctx);
    if (ret == 0) {
        ret = net_context_bind(remote_stop_ctx, (struct net_sockaddr *)&addr, sizeof(addr));
    }
    if (ret == 0) {
        ret = net_context_recv(remote_stop_ctx, remote_stop_received, K_NO_WAIT, NULL);
    }
    if (ret != 0) {
        printf("Remote stop not available (%d)\n", ret); // the run is not affected, only the stop
        if (remote_stop_ctx != NULL) {
            net_context_put(remote_stop_ctx);
            remote_stop_ctx = NULL;
        }
    }
}

// After lf_start() returned: the upload has its own timeouts (and the task watchdog still runs), so neither the
// forced reboot nor the listener is needed any more. Frees the context for the upload socket.
static void stop_remote_stop_listener(void) {
    remote_stop_end();
    k_timer_stop(&remote_stop_timer);
    if (remote_stop_ctx != NULL) {
        net_context_put(remote_stop_ctx);
        remote_stop_ctx = NULL;
    }
}

int main(void) {
    if (0 != init()) { // platform dependent custom initialization
        printf("Init failed, rebooting...\n");
        sys_reboot(SYS_REBOOT_COLD); // reboot into linc-boot bootloader
        return -1;
    }
    
#if defined(CONFIG_COAP)
    // Before lf_start: the CoAP network channel reads the default parameters when it is constructed.
    init_coap_transmission_parameters();
#endif

#if NET_MONITOR_PERIOD_MS > 0
#if defined(CLKMON)
    clkmon_init();
#endif
    start_net_monitor();
#endif
    start_remote_stop_listener();
    printf("Initialized, starting micro-LF runtime!\n");
    record_lf_start_time();
    lf_start(); // run lingua franca (until LF shutdown/timeout)
    stop_remote_stop_listener();

    printf("micro-LF runtime terminated, sending measurements...\n");
#if NET_MONITOR_PERIOD_MS > 0 && defined(CLKMON)
    clkmon_print("end"); // whole run (from main() to the shutdown), in case periodic lines were dropped by the log
#endif
#if defined(CONFIG_NET_STATISTICS_USER_API) && !defined(BENCHMARK_QUIET)
    print_net_diagnostics(); // before the upload, which adds its own traffic
#endif
#if defined(CONFIG_THREAD_ANALYZER)
    k_msleep(200); // let the log thread send the lines above, so the stack report does not overflow the log buffer
    thread_analyzer_print(0); // stack usage of every thread that still exists, and of the ISR stack
    k_msleep(200);
#endif
    send_measurements(); // send results after completion

    printf("Rebooting...\n");
    k_msleep(1000);
    sys_reboot(SYS_REBOOT_COLD); // reboot into linc-boot bootloader
    return 0;
}

static int init_watchdog() {
    // The bootloader starts the hardware watchdog (~8s) before it boots the application. It guards only the boot:
    // once the task watchdog (a kernel timer with a long timeout) runs, the hardware watchdog is disabled.
    // (Using it as the task_wdt's hardware fallback, fed every CONFIG_TASK_WDT_MIN_TIMEOUT ms, reset the devices
    // right after boot.)
    assert(device_is_ready(wdt));

    // Safety: (re)start the hardware watchdog with 8s ourselves, independent of how the bootloader left it, so the
    // device resets if the task watchdog setup below fails or hangs.
    struct wdt_timeout_cfg wdt_config;
    wdt_config.flags = WDT_FLAG_RESET_SOC;
    wdt_config.window.min = 0;
    wdt_config.window.max = 8000; // 8s timeout
    wdt_config.callback = NULL;
    if (0 > wdt_install_timeout(wdt, &wdt_config)) {
        printf("Failed to install watchdog timeout!\n");
        return -1;
    }
    if (0 > wdt_setup(wdt, WDT_OPT_PAUSE_HALTED_BY_DBG)) {
        printf("Failed to setup watchdog!\n");
        return -1;
    }

    if (0 > task_wdt_init(wdt)) {
        printf("Task Watchdog init failed!\n");
        return -1;
    }

    // The only task watchdog channel is never fed: it resets the device TIMEOUT_SEC after boot at the latest.
    if (0 > task_wdt_add(TIMEOUT_SEC*1000 /*timeout in ms*/, NULL /*no callback -> system reset handler*/, NULL /*no user data*/)) {
        printf("Task Watchdog add failed!\n");
        return -1;
    }

    printf("Task Watchdog started with timeout %ds!\n", TIMEOUT_SEC);
    // disable the hardware watchdog, the task watchdog with the longer timeout takes over
    if (0 > wdt_disable(wdt)) {
        printf("Could not disable hardware watchdog!\n");
        return -1;
    }
    return 0;
}

static void link_mgmt_handler(struct net_mgmt_event_callback *cb,
                              uint64_t mgmt_event,
                              struct net_if *iface) {
    if (mgmt_event == NET_EVENT_IF_UP) {
        // printf("Ethernet link UP\n");
        k_sem_give(&eth_link_sem);
    } else if (mgmt_event == NET_EVENT_IF_DOWN) {
        // printf("Ethernet link DOWN\n");
    }
}

// LF address of this federate. federate_address.c (generated per federate by scripts/benchmark_config.py, see
// build_benchmark.sh and build.sh) overrides this weak default with the address lfc assigned to the federate. All
// zero (no generated file, e.g. a non-federated program): the controller's own address 192.168.1.<id>.
// 192.168.1.x is pinned: it only runs on controller x (programs with lamps). 192.168.2.x (and any other address)
// is free: the federate runs on whichever controller run_benchmarks.py flashes it to.
__attribute__((weak)) const uint8_t lf_federate_ipv4[4] = {0, 0, 0, 0};

static int init_network(uint8_t id, const uint8_t ip[4]) {
    struct net_if *iface = net_if_get_default();

    // MAC: from the controller id (unique per board), not from the LF address. A board that still runs linc-boot
    // has the same MAC, so two boards never share one.
    uint8_t mac_addr[6] = { 0x42, 0x6C, 0x69, 0x6e, 0x6b, (uint8_t)id };
    struct ethernet_req_params eth_params;
    memcpy(eth_params.mac_address.addr, mac_addr, sizeof(mac_addr));

    // IP
    struct in_addr addr = {{{ ip[0], ip[1], ip[2], ip[3] }}};
    // NETMASK
    struct in_addr netmask = {{{ 255, 255, 0, 0}}};
    // GATEWAY
    struct in_addr gateway = {{{ 192, 168, 0, 1}}};

    // set MAC address
    if (0 != net_if_down(iface)) {
        printf("Could not deactivate interface to set mac-address!\n");
        return -1;
    }
    if (0 > net_mgmt(NET_REQUEST_ETHERNET_SET_MAC_ADDRESS, iface, &eth_params, sizeof(eth_params))) {
        printf("Could not set mac address!\n");
    }
    if (0 != net_if_up(iface)) {
        printf("Could not re-activate interface after setting mac-address!\n");
        return -1;
    }

    // set IP address
    if (NULL == net_if_ipv4_addr_add(iface, &addr, NET_ADDR_MANUAL, 0)) {
        printf("Failed to set IP address!\n");
        return -1;
    }
    // printf("IP address setup done!\n");

    // set NETMASK
    if (!net_if_ipv4_set_netmask_by_addr(iface, &addr, &netmask)) {
        printf("Failed to set netmask!\n");
        return -1;
    }
    // printf("Netmask setup done!\n");

    // set GATEWAY
    net_if_ipv4_set_gw(iface, &gateway);
    // printf("Gateway setup done!\n");

    // wait for ethernet link
    net_mgmt_init_event_callback(&lnk_cb, link_mgmt_handler, NET_EVENT_IF_UP | NET_EVENT_IF_DOWN);
    net_mgmt_add_event_callback(&lnk_cb);

    if (!net_if_is_up(iface)) {
        printf("Waiting for ethernet link...\n");
        k_sem_take(&eth_link_sem, K_FOREVER);
    }
    // else { printf("Ethernet link is already UP!\n"); }

    char hostname[16];
    snprintf(hostname, sizeof(hostname), "zephyr-id-%u", id);

    if (0 > net_hostname_set(hostname, strlen(hostname))) {
        printf("Could not set hostname, using default instead\n");
    }
    // printf("Network interface setup done!\n");
    return 0;
}

#if defined(CONFIG_LOG_BACKEND_NET)
static int __attribute__((unused)) init_net_logging() {
    // printf("Starting network logging backend\n");

    if (!log_backend_net_set_addr("192.168.0.1:59072")) {
        printf("Failed to set network log backend address\n");
        return -1;
    }
    const struct log_backend *net_backend = log_backend_net_get();
    if (net_backend == NULL) {
        printf("Failed to get network log backend\n");
        return -1;
    }

    log_backend_net_start();
    // printf("Log backend active after start: %s\n", log_backend_is_active(net_backend) ? "true":"false");
    return 0;
}
#endif

static uint8_t own_id = 0;

uint8_t node_id(void) {
    return own_id;
}

static int init(void) {
    // printf("Initializing watchdog...\n");
    int ret = init_watchdog();
    if (ret < 0) {
        return ret;
    }

    // get ID from linc-boot
    volatile uint32_t* watchdog_scratch0 = (uint32_t*)0x4005800c;
    uint32_t id = *watchdog_scratch0; // watchdog scratch register 0

    printf("ID=%d\n", id);
    if (id == 0 || id > 255) {
        printf("cannot use id equal to 0 or greater than 255\n");
        return -1;
    }

    own_id = (uint8_t)id;
    uint8_t ip[4] = { 192, 168, 1, (uint8_t)id };
    if (lf_federate_ipv4[0] != 0) {
        memcpy(ip, lf_federate_ipv4, sizeof(ip));
    }
    if (ip[0] == 192 && ip[1] == 168 && ip[2] == 1 && ip[3] != id) {
        // A pinned federate (e.g. a program with lamps) flashed to the wrong controller: do not start.
        printk("Federate address 192.168.1.%u is pinned to controller %u, but this is controller %u\n", ip[3], ip[3],
               id);
        return -1;
    }
    printf("IP=%u.%u.%u.%u\n", ip[0], ip[1], ip[2], ip[3]);

    // printf("Initializing network interface...\n");
    ret = init_network(id, ip);
    if (ret < 0) {
        return ret;
    }

#if defined(CONFIG_LOG_BACKEND_NET) && !defined(BENCHMARK_QUIET) // logging=OFF: no log subsystem at all
    ret = init_net_logging();
    if (ret < 0) {
        return ret;
    }
#endif
    return 0;
}

uint8_t random_byte(void) {
    return sys_rand8_get();
}
