// benchmark: Zephyr part (raw clock, thread CPU and stack statistics, network and CoAP counters, upload via TCP or
// CoAP). See benchmark_platform.h.
#include <zephyr/version.h>
#include <zephyr/net/socket.h>
#if defined(CONFIG_COAP)
#include <zephyr/net/coap.h>
#endif

#include <string.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>
#include <zephyr/sys/byteorder.h>

#include "benchmark.h"
#include "benchmark_platform.h"

// The raw (not clock-synchronized) platform clock of reactor-uc, see reactor-uc/src/platform/zephyr/zephyr.c.
// It ignores its argument, so it can be called before the runtime and its platform are initialized.
// Using the same function guarantees that boot time and startup time are read from the same clock.
instant_t PlatformZephyr_get_physical_time(Platform *super);

instant_t benchmark_raw_time(void) {
    return PlatformZephyr_get_physical_time(NULL);
}

static atomic_t runtime_events[RUNTIME_RECORD_EVENTS];

void benchmark_event_inc(unsigned event) {
    atomic_inc(&runtime_events[event]);
}

uint32_t benchmark_event_get(unsigned event) {
    return (uint32_t)atomic_get(&runtime_events[event]);
}

// CPU cycles per thread group from Zephyr's thread runtime statistics. Needs CONFIG_THREAD_RUNTIME_STATS,
// CONFIG_THREAD_MONITOR, CONFIG_THREAD_STACK_INFO, CONFIG_INIT_STACKS and CONFIG_THREAD_NAME (see prj.conf); without
// them, cycles and stack_used stay 0.
#if defined(CONFIG_THREAD_RUNTIME_STATS) && defined(CONFIG_THREAD_MONITOR) && defined(CONFIG_THREAD_NAME)
#define RUNTIME_THREAD_STATS 1

static bool name_starts_with(const char *name, const char *prefix) {
    return strncmp(name, prefix, strlen(prefix)) == 0;
}

static int runtime_thread_group(const struct k_thread *thread) {
    const char *name = k_thread_name_get((k_tid_t)thread);
    if (name == NULL) {
        return THREAD_GROUP_OTHER;
    }
    if (strcmp(name, "main") == 0) {
        return THREAD_GROUP_MAIN;
    }
    if (strcmp(name, "idle") == 0) {
        return THREAD_GROUP_IDLE;
    }
    if (strcmp(name, "logging") == 0) {
        return THREAD_GROUP_LOGGING;
    }
    if (name_starts_with(name, "rx_q")) {
        return THREAD_GROUP_NET_RX;
    }
    if (name_starts_with(name, "tx_q")) {
        return THREAD_GROUP_NET_TX;
    }
    if (name_starts_with(name, "eth_")) {
        return THREAD_GROUP_ETH;
    }
    if (name_starts_with(name, "coap_server")) {
        return THREAD_GROUP_COAP_SERVER;
    }
    if (strcmp(name, "lf_coap_client") == 0) {
        return THREAD_GROUP_COAP_CLIENT;
    }
    return THREAD_GROUP_OTHER;
}

static void runtime_add_thread_cycles(const struct k_thread *thread, void *user_data) {
    uint64_t *cycles = (uint64_t *)user_data;
    k_thread_runtime_stats_t stats;
    if (k_thread_runtime_stats_get((k_tid_t)thread, &stats) == 0) {
        cycles[runtime_thread_group(thread)] += stats.execution_cycles;
    }
}

/** CPU cycles per thread group since boot, and of the whole CPU (idle included). */
static void runtime_read_cycles(uint64_t cycles[THREAD_GROUPS], uint64_t *cycles_all) {
    memset(cycles, 0, THREAD_GROUPS * sizeof(uint64_t));
    k_thread_foreach(runtime_add_thread_cycles, cycles);
    k_thread_runtime_stats_t all;
    *cycles_all = k_thread_runtime_stats_all_get(&all) == 0 ? all.execution_cycles : 0;
}

#if defined(CONFIG_THREAD_STACK_INFO) && defined(CONFIG_INIT_STACKS)
static void runtime_add_thread_stack(const struct k_thread *thread, void *user_data) {
    uint32_t *stack_used = (uint32_t *)user_data;
    size_t unused;
    if (k_thread_stack_space_get(thread, &unused) == 0) {
        uint32_t used = (uint32_t)(thread->stack_info.size - unused);
        int group = runtime_thread_group(thread);
        if (used > stack_used[group]) {
            stack_used[group] = used;
        }
    }
}
#endif
#endif

static uint64_t runtime_cycles_at_startup[THREAD_GROUPS];
static uint64_t runtime_cycles_all_at_startup;

void benchmark_platform_runtime_startup(void) {
#if defined(RUNTIME_THREAD_STATS)
    runtime_read_cycles(runtime_cycles_at_startup, &runtime_cycles_all_at_startup);
#endif
}

bool benchmark_platform_runtime_shutdown(RuntimeRecord *record) {
#if defined(RUNTIME_THREAD_STATS)
    uint64_t cycles[THREAD_GROUPS];
    uint64_t cycles_all;
    runtime_read_cycles(cycles, &cycles_all);
    for (int i = 0; i < THREAD_GROUPS; i++) {
        record->cycles[i] = cycles[i] - runtime_cycles_at_startup[i];
    }
    record->cycles_all = cycles_all - runtime_cycles_all_at_startup;
    return true;
#else
    (void)record;
    return false;
#endif
}

#if defined(CONFIG_COAP)
#include "reactor-uc/platform/zephyr/coap_udp_ip_channel.h"
// Weak: only linked if the federate uses a CoAP channel.
void CoapUdpIpChannel_get_total_stats(CoapUdpIpChannelTotalStats *stats) __attribute__((weak));
#endif
#if defined(CONFIG_NET_STATISTICS_USER_API)
#include <zephyr/net/net_stats.h>
#endif

void benchmark_platform_runtime_finish(RuntimeRecord *record) {
    (void)record;
#if defined(RUNTIME_THREAD_STATS) && defined(CONFIG_THREAD_STACK_INFO) && defined(CONFIG_INIT_STACKS)
    memset(record->stack_used, 0, sizeof(record->stack_used));
    k_thread_foreach(runtime_add_thread_stack, record->stack_used);
#endif
#if defined(CONFIG_COAP)
    if (CoapUdpIpChannel_get_total_stats != NULL) {
        CoapUdpIpChannelTotalStats coap;
        _Static_assert(sizeof(coap) == RUNTIME_RECORD_COAP * sizeof(uint32_t), "update RuntimeRecord.coap");
        CoapUdpIpChannel_get_total_stats(&coap);
        memcpy(record->coap, &coap, sizeof(coap));
    }
#endif
#if defined(CONFIG_NET_STATISTICS_USER_API)
    struct net_stats st;
    if (net_mgmt(NET_REQUEST_STATS_GET_ALL, NULL, &st, sizeof(st)) == 0) {
        record->net[0] = st.ipv4.recv;
        record->net[1] = st.ipv4.drop;
        record->net[2] = st.udp.recv;
        record->net[3] = st.udp.drop;
#if defined(CONFIG_NET_STATISTICS_TCP)
        record->net[4] = st.tcp.recv;
        record->net[5] = st.tcp.drop;
#endif
        record->net[6] = st.processing_error;
    }
#endif
}

// The measurements are uploaded to the metrics-collector at COLLECTOR_IP after the benchmark: via TCP if TCP
// is enabled in the network stack (CONFIG_NET_TCP), otherwise via CoAP (CONFIG_COAP). This does not
// depend on the network channel used by the federates. Only one transport is used, so the measurements are
// never sent twice. Only the valid measurements are sent, as raw little-endian int64 values. The node id is
// the last byte of the source IP address. Without TCP and CoAP, the measurements are only printed to the log.
#define COLLECTOR_IP "192.168.0.1"

#if defined(CONFIG_NET_TCP)
#define UPLOAD_TRANSPORT "TCP"
#elif defined(CONFIG_COAP)
#define UPLOAD_TRANSPORT "CoAP"
#endif

#if defined(CONFIG_COAP) && !defined(CONFIG_NET_TCP)
// Confirmable CoAP POST requests, built with Zephyr's CoAP packet API and sent on a plain UDP socket (like the
// network channel's client; Zephyr's coap_client is not enabled).
// The upload is stop-and-wait, so it needs only one request buffer on the stack: every chunk is retransmitted
// with exponential backoff (Zephyr's default CoAP transmission parameters) until the collector acknowledged it.
//   POST /m/build/<id>              build id (BENCHMARK_BUILD_ID, always sent first)
//   POST /m/<field>/<byte offset>   payload: the raw bytes of the field
//   POST /m/startup                 payload: the startup record (STARTUP_RECORD_LEN int64), if recorded
//   POST /m/shutdown                payload: the shutdown record (SHUTDOWN_RECORD_LEN int64), if recorded
//   POST /m/tardy/<count>           <count> tardy inputs in total (always sent, also if 0)
//   POST /m/clocksync/<count>       <count> clock-sync rounds in total (always sent, also if 0)
//   POST /m/done/<count>            all chunks sent, <count> measurements are valid
// Fields: 0 = logical, 1 = physical, 2 = latency, 3 = tardiness (min(tardy count, N_TARDY) values, may be empty),
// 4 = clock-sync records (min(rounds, N_CLOCK_SYNC) ClockSyncRecords, may be empty).
#define COLLECTOR_PORT 5683
#define CHUNK_SIZE     256 // whole int64 values per request (independent of the network channel's message size)
#define SEND_ATTEMPTS  5
#define UPLOAD_HEADER_SIZE 48 // CoAP header, token and options (longest: "m/clocksync/<count>" or "m/<f>/<offset>")
#define UPLOAD_SEPARATE_RESPONSE_TIMEOUT_MS 1000 // if the collector sends an empty ACK and the response later

static int upload_sock = -1;

/** Wait up to @p timeout_ms for a datagram on the upload socket and parse it. Returns false on timeout. */
static bool upload_receive(struct coap_packet *rsp, uint8_t *buf, size_t buf_size, int64_t timeout_ms) {
    int64_t deadline = k_uptime_get() + timeout_ms;
    int64_t remaining;
    while ((remaining = deadline - k_uptime_get()) > 0) {
        struct zsock_pollfd pfd = {.fd = upload_sock, .events = ZSOCK_POLLIN};
        if (zsock_poll(&pfd, 1, (int)remaining) <= 0) {
            return false;
        }
        int n = zsock_recv(upload_sock, buf, buf_size, 0);
        if (n > 0 && coap_packet_parse(rsp, buf, (uint16_t)n, NULL, 0) == 0) {
            return true;
        }
    }
    return false;
}

static bool upload_token_matches(const struct coap_packet *rsp, const uint8_t *token, uint8_t tkl) {
    uint8_t rsp_token[COAP_TOKEN_MAX_LEN];
    return coap_header_get_token(rsp, rsp_token) == tkl && memcmp(rsp_token, token, tkl) == 0;
}

/** Send one confirmable POST and wait for the response. Returns the CoAP response code or a negative errno. */
static int upload_request(const struct sockaddr *collector, const char *path, const uint8_t *data, size_t len) {
    uint8_t buf[UPLOAD_HEADER_SIZE + CHUNK_SIZE];
    uint8_t token[COAP_TOKEN_MAX_LEN];
    memcpy(token, coap_next_token(), sizeof(token));
    uint16_t id = coap_next_id();

    struct coap_packet req;
    int ret = coap_packet_init(&req, buf, sizeof(buf), COAP_VERSION_1, COAP_TYPE_CON, sizeof(token), token,
                               COAP_METHOD_POST, id);
    if (ret == 0) {
        ret = coap_packet_set_path(&req, path); // one Uri-Path option per segment
    }
    if (ret == 0 && len > 0) {
        ret = coap_append_option_int(&req, COAP_OPTION_CONTENT_FORMAT, COAP_CONTENT_FORMAT_APP_OCTET_STREAM);
        if (ret == 0) {
            ret = coap_packet_append_payload_marker(&req);
        }
        if (ret == 0) {
            ret = coap_packet_append_payload(&req, data, len);
        }
    }
    if (ret < 0) {
        return ret;
    }

    uint8_t rx[64];
    struct coap_packet rsp;
    struct coap_transmission_parameters params = coap_get_transmission_parameters();
    uint32_t timeout_ms = params.ack_timeout;
    for (int tx = 0; tx <= params.max_retransmission; tx++) {
        if (zsock_sendto(upload_sock, req.data, req.offset, 0, collector, sizeof(struct sockaddr_in)) < 0) {
            return -errno;
        }
        int64_t deadline = k_uptime_get() + timeout_ms;
        int64_t remaining;
        while ((remaining = deadline - k_uptime_get()) > 0 && upload_receive(&rsp, rx, sizeof(rx), remaining)) {
            // Only the ACK of this request counts (late ACKs of earlier retransmissions are ignored).
            if (coap_header_get_type(&rsp) != COAP_TYPE_ACK || coap_header_get_id(&rsp) != id) {
                continue;
            }
            uint8_t code = coap_header_get_code(&rsp);
            if (code != COAP_CODE_EMPTY) {
                return code; // piggybacked response
            }
            // Empty ACK: the response follows separately (with our token) and must be acknowledged if confirmable.
            int64_t separate_deadline = k_uptime_get() + UPLOAD_SEPARATE_RESPONSE_TIMEOUT_MS;
            while ((remaining = separate_deadline - k_uptime_get()) > 0 &&
                   upload_receive(&rsp, rx, sizeof(rx), remaining)) {
                if (!upload_token_matches(&rsp, token, sizeof(token)) || coap_header_get_code(&rsp) == COAP_CODE_EMPTY) {
                    continue;
                }
                if (coap_header_get_type(&rsp) == COAP_TYPE_CON) {
                    uint8_t ack_buf[COAP_TOKEN_MAX_LEN + 4];
                    struct coap_packet ack;
                    if (coap_ack_init(&ack, &rsp, ack_buf, sizeof(ack_buf), COAP_CODE_EMPTY) == 0) {
                        (void)zsock_sendto(upload_sock, ack.data, ack.offset, 0, collector, sizeof(struct sockaddr_in));
                    }
                }
                return coap_header_get_code(&rsp);
            }
            return -ETIMEDOUT;
        }
        timeout_ms = timeout_ms * params.coap_backoff_percent / 100;
    }
    return -ETIMEDOUT;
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


static bool upload_measurements(const struct sockaddr *collector, const BenchmarkUpload *u) {
    upload_sock = zsock_socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (upload_sock < 0) {
        printf("Failed to create upload socket: %d\n", errno);
        return false;
    }

    const size_t len = u->count * sizeof(instant_t); // only the valid measurements
    char build_path[32];
    char path[32];
    char tardy_path[32];
    char clock_sync_path[32];
    snprintf(build_path, sizeof(build_path), "m/build/%u", (unsigned)u->build_id);
    snprintf(path, sizeof(path), "m/done/%u", (unsigned)u->count);
    snprintf(tardy_path, sizeof(tardy_path), "m/tardy/%u", (unsigned)u->tardy_total);
    snprintf(clock_sync_path, sizeof(clock_sync_path), "m/clocksync/%u", (unsigned)u->clock_sync_total);
    bool ok = send_chunk(collector, build_path, NULL, 0) && send_field(collector, 0, u->logical, len) &&
              send_field(collector, 1, u->physical, len) && send_field(collector, 2, u->latencies, len) &&
              send_field(collector, 3, u->tardiness, u->tardy_stored * sizeof(interval_t)) &&
              send_chunk(collector, tardy_path, NULL, 0) &&
              send_field(collector, 4, u->clock_sync, u->clock_sync_stored * sizeof(ClockSyncRecord)) &&
              send_chunk(collector, clock_sync_path, NULL, 0) &&
              (u->startup == NULL || send_chunk(collector, "m/startup", (const uint8_t *)u->startup,
                                                STARTUP_RECORD_LEN * sizeof(instant_t))) &&
              (u->shutdown == NULL || send_chunk(collector, "m/shutdown", (const uint8_t *)u->shutdown,
                                                 SHUTDOWN_RECORD_LEN * sizeof(instant_t))) &&
              send_chunk(collector, "m/runtime", (const uint8_t *)u->runtime, sizeof(RuntimeRecord)) &&
              send_chunk(collector, path, NULL, 0);
    zsock_close(upload_sock);
    return ok;
}

#elif defined(CONFIG_NET_TCP)
// One TCP connection with the byte stream of benchmark_tcp_segments (see benchmark_platform.h).
#define COLLECTOR_PORT 1234

// Bytes of the upload sent so far, and whether a stall (no free network buffer) was already reported.
static size_t upload_sent;
static bool upload_stall_reported;

static bool send_all(int sock, const void *buf, size_t len) {
    const uint8_t *ptr = (const uint8_t *)buf;
    while (len > 0) {
        ssize_t sent = zsock_send(sock, ptr, len, 0);
        if (sent < 0) {
            if (errno == EINTR) {
                continue; // interrupted, retry immediately
            }
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                // Network buffers temporarily full (e.g. still held by the closing federate connections).
                if (!upload_stall_reported) {
                    printf("Upload stalled after %u bytes (errno %d), retrying\n", (unsigned)upload_sent, errno);
                    upload_stall_reported = true;
                }
                k_msleep(10);
                continue;
            }
            printf("Send failed: %d after %u bytes\n", errno, (unsigned)upload_sent);
            return false;
        }
        if (sent == 0) {
            return false; // peer closed the connection
        }
        ptr += sent;
        len -= sent;
        upload_sent += sent;
    }
    return true;
}

static bool upload_measurements(const struct sockaddr *collector, const BenchmarkUpload *u) {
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

    BenchmarkSegment seg[BENCHMARK_TCP_SEGMENTS];
    size_t n = benchmark_tcp_segments(u, seg);
    bool ok = n > 0;
    for (size_t i = 0; ok && i < n; i++) {
        ok = send_all(sock, seg[i].data, seg[i].len);
    }
    zsock_shutdown(sock, ZSOCK_SHUT_RDWR);
    zsock_close(sock);
    return ok;
}
#endif

bool benchmark_platform_upload(const BenchmarkUpload *upload, bool *attempted) {
#if defined(UPLOAD_TRANSPORT)
    struct sockaddr_in collector = {0};
    collector.sin_family = AF_INET;
    collector.sin_port = htons(COLLECTOR_PORT);
    zsock_inet_pton(AF_INET, COLLECTOR_IP, &collector.sin_addr);
    printf("Uploading %u measurements (build id %u) to %s:%d via %s\n", (unsigned)upload->count,
           (unsigned)upload->build_id, COLLECTOR_IP, COLLECTOR_PORT, UPLOAD_TRANSPORT);
    *attempted = true;
    return upload_measurements((struct sockaddr *)&collector, upload);
#else
    (void)upload;
    *attempted = false;
    return false;
#endif
}
