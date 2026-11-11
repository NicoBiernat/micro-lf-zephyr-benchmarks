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

#include <zephyr/task_wdt/task_wdt.h>
#include <zephyr/random/random.h>
#include <zephyr/sys/reboot.h>
#include <zephyr/fatal_types.h>

#include <zephyr/logging/log.h>
#include <zephyr/logging/log_backend.h>
#include <zephyr/logging/log_backend_net.h>

#include "reactor-uc/reactor-uc.h"
#include "lf_start.h"

#define IS_MAIN_C
#include "benchmark.h"

LOG_MODULE_REGISTER(BENCHMARK);

static const uint32_t TIMEOUT_SEC = 300; // 5 min

static const struct device *const wdt = DEVICE_DT_GET(DT_ALIAS(watchdog0));

static struct net_mgmt_event_callback lnk_cb;
static K_SEM_DEFINE(eth_link_sem, 0, 1);

// Catch kernel panics from Zephyr
void k_sys_fatal_error_handler(unsigned int reason, const struct arch_esf* esf) {
  (void)esf;
  printf("Zephyr kernel panic reason = %d\n", reason);
  k_msleep(1000);
  sys_reboot(SYS_REBOOT_COLD);
}

int init(void);

void send_measurements(void);

int main(void) {
    if (0 != init()) { // platform dependent custom initialization
        printf("Init failed, rebooting...\n");
        sys_reboot(SYS_REBOOT_COLD); // reboot into linc-boot bootloader
        return -1;
    }

    printf("Initialized, starting micro-LF runtime!\n");
    lf_start(); // run lingua franca (until LF shutdown/timeout)

    printf("micro-LF runtime terminated, sending measurements...\n");
    send_measurements(); // send results after completion

    printf("Rebooting...\n");
    k_msleep(1000);
    sys_reboot(SYS_REBOOT_COLD); // reboot into linc-boot bootloader
    return 0;
}

int init_watchdog() {
    // configure hardware watchdog
    assert(device_is_ready(wdt));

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
    // printf("Hardware watchdog setup done!\n");

    // configure zephyr task watchdog to reset after some (large timeout)
    if (0 > task_wdt_init(NULL /* don't setup HW watchdog here */)) {
        printf("Task Watchdog init failed!\n");
        return -1;
    }

    if (0 > task_wdt_add(TIMEOUT_SEC*1000 /*timeout in ms*/, NULL /*no callback -> system reset handler*/, NULL /*no user data*/)) {
        printf("Task Watchdog add failed!\n");
        return -1;
    }

    printf("Task Watchdog started with timeout %ds!\n", TIMEOUT_SEC);
    // disable the HW wdt since we started the longer task_wdt
    if (0 > wdt_disable(wdt)) {
        printf("Could not disable hardware watchdog!\n");
        return -1;
    }
    // printf("Disabled hardware watchdog!\n");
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

int init_network(uint8_t id) {
    struct net_if *iface = net_if_get_default();

    // MAC
    uint8_t mac_addr[6] = { 0x42, 0x6C, 0x69, 0x6e, 0x6b, (uint8_t)id };
    struct ethernet_req_params eth_params;
    memcpy(eth_params.mac_address.addr, mac_addr, sizeof(mac_addr));

    // IP
    struct in_addr addr = {{{ 192, 168, 1, (uint8_t)id}}};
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

int init_net_logging() {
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

/*
    TODO:
    - watchdog reset / feed DONE (maybe integrate in a contained reactor?)
    - logging over uart (or RTT or ideally network) DONE (uart works for now! -> try out Zephyr's network logging)
    - uLF startup-timeout annotation (and use it!) -> NO, use Zephyr task_wdt for longer timeout
*/
int init(void) {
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

    // printf("Initializing network interface...\n");
    ret = init_network(id);
    if (ret < 0) {
        return ret;
    }

    ret = init_net_logging();
    if (ret < 0) {
        return ret;
    }
    return 0;
}

// TODO: maybe move benchmark related functions and variables into separate file

// benchmark
// memory usage: 4 * 8 bytes * N_MEASUREMENTS (= 32KiB)


static instant_t logical[N_MEASUREMENTS];
static instant_t physical[N_MEASUREMENTS];
static interval_t latencies[N_MEASUREMENTS];
static interval_t lags[N_MEASUREMENTS];
static size_t measurement_index = 0;

uint8_t random_byte(void) {
    return sys_rand8_get();
}

bool new_measurement(instant_t logical_time, instant_t physical_time, instant_t physical_time_at_start) {
    if (measurement_index >= N_MEASUREMENTS) {
        return false;
    }
    interval_t latency = physical_time - physical_time_at_start;
    interval_t lag = physical_time - logical_time;

    logical[measurement_index] = logical_time;
    physical[measurement_index] = physical_time;
    latencies[measurement_index] = latency;
    lags[measurement_index] = lag; // TODO: this is kinda redundant if we now collect logical and physical time
    measurement_index++;

    return measurement_index < N_MEASUREMENTS;
}

void _print_measurements(interval_t *measurements, size_t length) {
    printf("[");
    for (size_t i = 0; i < length; i++) {
        if (i < length-1) {
            printf("%llu, ", measurements[i]);
        } else {
            printf("%llu", measurements[i]);
        }
    }
    printf("]\n");
}

void print_measurements() {
    printf("Logical times:");
    _print_measurements(logical, measurement_index);
    printf("Physical times:");
    _print_measurements(physical, measurement_index);
    printf("Lags:");
    _print_measurements(lags, measurement_index);
    printf("Latencies:");
    _print_measurements(latencies, measurement_index);
}

#define SERVER_IP   "192.168.0.1"  /* Replace with your target IP */
#define SERVER_PORT 1234

ssize_t send_all(int sock, const void *buf, size_t len, int flags) {
    const char *ptr = (const char *)buf;
    size_t bytes_left = len;
    ssize_t total_sent = 0;

    while (bytes_left > 0) {
        ssize_t sent = zsock_send(sock, ptr, bytes_left, flags);

        if (sent < 0) {
            // Handle non-blocking sockets or temporary buffer exhaustion
            if (errno == EINTR) {
                continue; // Interrupted by system call, retry immediately
            }
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                // If your socket is non-blocking, you should yield or wait for POLLOUT.
                // If it is blocking, this means net_pkt memory pools are temporarily full.
                k_msleep(10); // Short pause to let the network stack clear TX buffers
                continue;
            }
            // A critical error occurred (e.g., EPIPE, ECONNRESET)
            return -1;
        }

        // Peer closed the connection cleanly
        if (sent == 0) {
            break;
        }

        ptr += sent;
        bytes_left -= sent;
        total_sent += sent;
    }

    return total_sent;
}

void send_measurements() {
    // encode measurements with msgpack (optional)
    // send measurements via tcp

    printf("Starting TCP client\n");

    int sock = zsock_socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (sock < 0) {
        printf("Failed to create socket: %d\n", errno);
        return;
    }

    struct sockaddr_in server_addr;
    server_addr.sin_family = AF_INET;
    server_addr.sin_port = htons(SERVER_PORT);
    zsock_inet_pton(AF_INET, SERVER_IP, &server_addr.sin_addr);

    printf("Connecting to %s:%d...\n", SERVER_IP, SERVER_PORT);

    int max_retries = 5;
    while (zsock_connect(sock, (struct sockaddr *)&server_addr, sizeof(server_addr)) < 0) {
        printf("Connect failed: %d\n", errno);
        max_retries--;
        if (max_retries == 0) {
            printf("Couldn't connect to measurement collector, aborting\n");
            zsock_close(sock);
            return;
        }
        k_msleep(1000);
    }
    printf("Connected successfully!\n");

    // send logical times
    ssize_t bytes_sent = send_all(sock, logical, N_MEASUREMENTS*sizeof(instant_t), 0);
    if (bytes_sent < 0) {
        printf("Send failed: %d\n", errno);
    } else {
        printf("Sent %d bytes to server.\n", bytes_sent);
    }

    // send physical times
    bytes_sent = send_all(sock, physical, N_MEASUREMENTS*sizeof(instant_t), 0);
    if (bytes_sent < 0) {
        printf("Send failed: %d\n", errno);
    } else {
        printf("Sent %d bytes to server.\n", bytes_sent);
    }

    // send latencies
    bytes_sent = send_all(sock, latencies, N_MEASUREMENTS*sizeof(interval_t), 0);
    if (bytes_sent < 0) {
        printf("Send failed: %d\n", errno);
    } else {
        printf("Sent %d bytes to server.\n", bytes_sent);
    }

    // sen lags
    bytes_sent = send_all(sock, lags, N_MEASUREMENTS*sizeof(interval_t), 0);
    if (bytes_sent < 0) {
        printf("Send failed: %d\n", errno);
    } else {
        printf("Sent %d bytes to server.\n", bytes_sent);
    }
    k_msleep(1000);
    zsock_shutdown(sock, ZSOCK_SHUT_RDWR);
    zsock_close(sock);
    printf("Socket closed.\n");
}
