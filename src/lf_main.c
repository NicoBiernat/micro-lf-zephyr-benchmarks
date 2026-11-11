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
#if defined(CONFIG_COAP_CLIENT)
#include <zephyr/net/coap.h>
#include <zephyr/net/coap_client.h>
#endif
#include <zephyr/sys/byteorder.h>
#include <zephyr/version.h>
#include <string.h>

#include <zephyr/task_wdt/task_wdt.h>
#include <zephyr/random/random.h>
#include <zephyr/sys/reboot.h>
#include <zephyr/fatal_types.h>

#include <zephyr/logging/log.h>
#include <zephyr/logging/log_backend.h>
#include <zephyr/logging/log_backend_net.h>

#include "lf_start.h"

#define IS_MAIN_C
#include "benchmark.h"

LOG_MODULE_REGISTER(BENCHMARK);

static const uint32_t TIMEOUT_SEC = 300; // 5 min

static const struct device *const wdt = DEVICE_DT_GET(DT_ALIAS(watchdog0));

static struct net_mgmt_event_callback lnk_cb;
static K_SEM_DEFINE(eth_link_sem, 0, 1);

// Catch kernel panics from Zephyr
// void k_sys_fatal_error_handler(unsigned int reason, const struct arch_esf* esf) {
//   (void)esf;
//   printf("Zephyr kernel panic reason = %d\n", reason);
//   k_msleep(1000);
//   sys_reboot(SYS_REBOOT_COLD);
// }

// TODO: test if _exit works and reboots (fatal errors are caught in reactor-uc and call exit(1))

/* Overrides Zephyr's __weak _exit() implementation */
FUNC_NORETURN void _exit(int status) {
    printk("Application exited with status: %d\n", status);
    k_msleep(1000);
    sys_reboot(SYS_REBOOT_COLD);
    CODE_UNREACHABLE;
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
// memory usage: 3 * 8 bytes * N_MEASUREMENTS (= 24KiB for 1000 measurements)
// The lag is not stored, it is computed in post-processing: lag = physical - logical.

static instant_t logical[N_MEASUREMENTS];
static instant_t physical[N_MEASUREMENTS];
static interval_t latencies[N_MEASUREMENTS];
static size_t measurement_index = 0;

uint8_t random_byte(void) {
    return sys_rand8_get();
}

bool new_measurement(instant_t logical_time, instant_t physical_time, instant_t physical_time_at_start) {
    if (measurement_index >= N_MEASUREMENTS) {
        return false;
    }
    logical[measurement_index] = logical_time;
    physical[measurement_index] = physical_time;
    latencies[measurement_index] = physical_time - physical_time_at_start;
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
    printf("Latencies:");
    _print_measurements(latencies, measurement_index);
}

// The measurements are uploaded to the metrics-collector at COLLECTOR_IP after the benchmark: via TCP if TCP
// is enabled in the network stack (CONFIG_NET_TCP), otherwise via CoAP (CONFIG_COAP_CLIENT). This does not
// depend on the network channel used by the federates. Only one transport is used, so the measurements are
// never sent twice. Only the valid measurements are sent, as raw little-endian int64 values. The node id is
// the last byte of the source IP address. Without TCP and CoAP, the measurements are only printed to the log.
#define COLLECTOR_IP "192.168.0.1"

#if defined(CONFIG_NET_TCP)
#define UPLOAD_TRANSPORT "TCP"
#elif defined(CONFIG_COAP_CLIENT)
#define UPLOAD_TRANSPORT "CoAP"
#endif

#if defined(CONFIG_COAP_CLIENT) && !defined(CONFIG_NET_TCP)
// Confirmable CoAP POST requests with a dedicated CoAP client (separate from the federated network channel).
// Every chunk is retransmitted by the CoAP client until the collector acknowledged it.
//   POST /m/<field>/<byte offset>   payload: the raw bytes of the field
//   POST /m/done/<count>            all chunks sent, <count> measurements are valid
// Fields: 0 = logical, 1 = physical, 2 = latency.
#define COLLECTOR_PORT 5683
#define CHUNK_SIZE     768 // fits into CONFIG_COAP_CLIENT_MESSAGE_SIZE (880) incl. the CoAP header
#define SEND_ATTEMPTS  5

// Zephyr 4.3 changed the coap_client request and callback API.
#if ZEPHYR_VERSION_CODE >= ZEPHYR_VERSION(4, 2, 99)
#define UPLOAD_COAP_CLIENT_API_V2 1
#else
#define UPLOAD_COAP_CLIENT_API_V2 0
#endif

static struct coap_client upload_client; // needs CONFIG_COAP_CLIENT_MAX_INSTANCES >= channel clients + 1
static int upload_sock = -1;
static K_SEM_DEFINE(upload_done, 0, 1);
static int16_t upload_result;

static void upload_response(int16_t result_code, bool last_block) {
    if (last_block) {
        upload_result = result_code;
        k_sem_give(&upload_done);
    }
}

#if UPLOAD_COAP_CLIENT_API_V2
static void upload_cb(const struct coap_client_response_data *data, void *user_data) {
    (void)user_data;
    upload_response(data->result_code, data->last_block);
}
#else
static void upload_cb(int16_t result_code, size_t offset, const uint8_t *payload, size_t len, bool last_block,
                      void *user_data) {
    (void)offset;
    (void)payload;
    (void)len;
    (void)user_data;
    upload_response(result_code, last_block);
}
#endif

/** Send one confirmable POST and wait for the response. Returns the CoAP response code or a negative errno. */
static int upload_request(const struct sockaddr *collector, const char *path, const uint8_t *data, size_t len) {
    struct coap_client_request req;
    memset(&req, 0, sizeof(req));
    req.method = COAP_METHOD_POST;
    req.confirmable = true;
#if UPLOAD_COAP_CLIENT_API_V2
    strncpy(req.path, path, sizeof(req.path) - 1);
#else
    req.path = path; // stays valid, we block until the request completed
#endif
    req.fmt = COAP_CONTENT_FORMAT_APP_OCTET_STREAM;
    req.payload = data; // not copied: stays valid, we block until the request completed
    req.len = len;
    req.cb = upload_cb;

    int ret = -EAGAIN;
    // The client may still be busy for a moment after it called back for the previous request.
    for (int i = 0; i < 100 && (ret == -EAGAIN || ret == -EALREADY); i++) {
        ret = coap_client_req(&upload_client, upload_sock, collector, &req, NULL);
        if (ret == -EAGAIN || ret == -EALREADY) {
            k_msleep(1);
        }
    }
    if (ret < 0) {
        return ret;
    }
    // The CoAP client always calls back: with the response, or with an error after the last retransmission.
    k_sem_take(&upload_done, K_FOREVER);
    return upload_result;
}

static bool send_chunk(const struct sockaddr *collector, const char *path, const uint8_t *data, size_t len) {
    for (int attempt = 1; attempt <= SEND_ATTEMPTS; attempt++) {
        int ret = upload_request(collector, path, data, len);
        if (ret == COAP_RESPONSE_CODE_CHANGED) {
            return true;
        }
        printf("Uploading %s failed (%d), attempt %d/%d\n", path, ret, attempt, SEND_ATTEMPTS);
    }
    return false;
}

static bool send_field(const struct sockaddr *collector, int field, const void *values, size_t len) {
    char path[32];
    const uint8_t *bytes = (const uint8_t *)values;
    for (size_t offset = 0; offset < len; offset += CHUNK_SIZE) {
        size_t chunk = len - offset < CHUNK_SIZE ? len - offset : CHUNK_SIZE;
        snprintf(path, sizeof(path), "m/%d/%u", field, (unsigned)offset);
        if (!send_chunk(collector, path, bytes + offset, chunk)) {
            return false;
        }
    }
    return true;
}

static bool upload_measurements(const struct sockaddr *collector, size_t len) {
    upload_sock = zsock_socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (upload_sock < 0) {
        printf("Failed to create upload socket: %d\n", errno);
        return false;
    }
    int ret = coap_client_init(&upload_client, NULL);
    if (ret < 0) {
        printf("Failed to init upload CoAP client (%d). Check CONFIG_COAP_CLIENT_MAX_INSTANCES\n", ret);
        zsock_close(upload_sock);
        return false;
    }

    char path[32];
    snprintf(path, sizeof(path), "m/done/%u", (unsigned)measurement_index);
    bool ok = send_field(collector, 0, logical, len) && send_field(collector, 1, physical, len) &&
              send_field(collector, 2, latencies, len) && send_chunk(collector, path, NULL, 0);
    zsock_close(upload_sock);
    return ok;
}

#elif defined(CONFIG_NET_TCP)
// One TCP connection: <count: uint32> <logical: count x int64> <physical: count x int64> <latency: count x int64>
#define COLLECTOR_PORT 1234

static bool send_all(int sock, const void *buf, size_t len) {
    const uint8_t *ptr = (const uint8_t *)buf;
    while (len > 0) {
        ssize_t sent = zsock_send(sock, ptr, len, 0);
        if (sent < 0) {
            if (errno == EINTR) {
                continue; // interrupted, retry immediately
            }
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                k_msleep(10); // network buffers temporarily full
                continue;
            }
            printf("Send failed: %d\n", errno);
            return false;
        }
        if (sent == 0) {
            return false; // peer closed the connection
        }
        ptr += sent;
        len -= sent;
    }
    return true;
}

static bool upload_measurements(const struct sockaddr *collector, size_t len) {
    int sock = zsock_socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (sock < 0) {
        printf("Failed to create socket: %d\n", errno);
        return false;
    }
    int retries = 5;
    while (zsock_connect(sock, collector, sizeof(struct sockaddr_in)) < 0) {
        printf("Connect failed: %d\n", errno);
        if (--retries == 0) {
            zsock_close(sock);
            return false;
        }
        k_msleep(1000);
    }

    uint32_t count = sys_cpu_to_le32((uint32_t)measurement_index);
    bool ok = send_all(sock, &count, sizeof(count)) && send_all(sock, logical, len) &&
              send_all(sock, physical, len) && send_all(sock, latencies, len);
    zsock_shutdown(sock, ZSOCK_SHUT_RDWR);
    zsock_close(sock);
    return ok;
}
#endif

void send_measurements() {
#if defined(UPLOAD_TRANSPORT)
    struct sockaddr_in collector = {0};
    collector.sin_family = AF_INET;
    collector.sin_port = htons(COLLECTOR_PORT);
    zsock_inet_pton(AF_INET, COLLECTOR_IP, &collector.sin_addr);

    printf("Uploading %u measurements to %s:%d via %s\n", (unsigned)measurement_index, COLLECTOR_IP,
           COLLECTOR_PORT, UPLOAD_TRANSPORT);
    const size_t len = measurement_index * sizeof(instant_t); // only the valid measurements
    if (upload_measurements((struct sockaddr *)&collector, len)) {
        printf("Uploaded measurements\n");
    } else {
        printf("Uploading measurements failed\n");
    }
#else
    printf("Neither TCP nor CoAP is enabled, printing the measurements instead of uploading them\n");
    print_measurements();
#endif
}
