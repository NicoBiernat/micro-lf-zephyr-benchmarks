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
        _Static_assert(sizeof(coap) == sizeof(record->coap), "update RuntimeRecord.coap and proto/benchmark.options");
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

// Upload transports. The encoded upload (BenchmarkPayload, see benchmark_platform.h) goes to the metrics-collector at
// COLLECTOR_IP: via TCP if TCP is enabled in the network stack (CONFIG_NET_TCP), otherwise via CoAP (CONFIG_COAP).
// This does not depend on the network channel used by the federates. Only one transport is used, so the
// measurements are never sent twice. The node id is the last byte of the source IP address. Without TCP and CoAP,
// the measurements are only printed to the log.
#define COLLECTOR_IP "192.168.0.1"

#if defined(CONFIG_COAP) && !defined(CONFIG_NET_TCP)
#define UPLOAD_TRANSPORT "CoAP"
// One confirmable POST /upload with the payload. A payload larger than one block is sent with a block-wise transfer
// (RFC 7959, Block1 option, stop-and-wait): every block is a confirmable request, retransmitted with exponential
// backoff (Zephyr's default CoAP transmission parameters) until it is acknowledged. All blocks carry the same token,
// the first one the size of the whole payload (Size1). The collector answers each block but the last with 2.31
// Continue and the last one (or the only request) with its result: 2.04 Changed (accepted), 4.03 Forbidden (firmware
// of another build) or 4.00 Bad Request. The requests are built with Zephyr's CoAP packet API and sent on a plain
// UDP socket (like the network channel's client; Zephyr's coap_client is not enabled).
// Not 5683: that is the port of the LF CoAP channel, which a native federate on the collector's host (e.g. the
// Metronome conductor of T2.6) serves. Until 2026-12-12 the uploads went to 5683; the collector still listens there
// for older builds.
#define COLLECTOR_PORT 5690
#define UPLOAD_PATH "upload"
#define UPLOAD_BLOCK COAP_BLOCK_512
#define UPLOAD_BLOCK_BYTES 512
#define UPLOAD_HEADER_SIZE 40 // CoAP header, token and options (Uri-Path, Content-Format, Block1, Size1)
#define UPLOAD_SEPARATE_RESPONSE_TIMEOUT_MS 1000 // if the collector sends an empty ACK and the response later

// State of one transfer. The payload is copied straight into the request of the current block (no extra buffer).
typedef struct {
    int sock;
    struct sockaddr_in collector;
    uint8_t token[COAP_TOKEN_MAX_LEN]; // the same for all blocks of the transfer
    struct coap_block_context block;   // position of the current block in the payload
    bool blockwise;                    // the payload needs more than one block
    uint8_t buf[UPLOAD_HEADER_SIZE + UPLOAD_BLOCK_BYTES];
    struct coap_packet req; // request of the current block
    uint16_t id;            // its message id
    bool started;           // req holds the header and options of the current block
    size_t len;             // payload bytes in req
    bool done;              // the last block (or the only request) was answered
    int result; // response code of the last answered request, or a negative errno
} CoapUpload;

/** Wait up to @p timeout_ms for a datagram on the upload socket and parse it. Returns false on timeout. */
static bool upload_receive(int sock, struct coap_packet *rsp, uint8_t *buf, size_t buf_size, int64_t timeout_ms) {
    int64_t deadline = k_uptime_get() + timeout_ms;
    int64_t remaining;
    while ((remaining = deadline - k_uptime_get()) > 0) {
        struct zsock_pollfd pfd = {.fd = sock, .events = ZSOCK_POLLIN};
        if (zsock_poll(&pfd, 1, (int)remaining) <= 0) {
            return false;
        }
        int n = zsock_recv(sock, buf, buf_size, 0);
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

/** Send a confirmable request (message id @p id) and wait for its response. Returns the CoAP response code or a
 * negative errno. */
static int upload_exchange(CoapUpload *u, const struct coap_packet *req, uint16_t id) {
    const struct sockaddr *collector = (const struct sockaddr *)&u->collector;
    uint8_t rx[64];
    struct coap_packet rsp;
    struct coap_transmission_parameters params = coap_get_transmission_parameters();
    uint32_t timeout_ms = params.ack_timeout;
    for (int tx = 0; tx <= params.max_retransmission; tx++) {
        if (zsock_sendto(u->sock, req->data, req->offset, 0, collector, sizeof(u->collector)) < 0) {
            return -errno;
        }
        int64_t deadline = k_uptime_get() + timeout_ms;
        int64_t remaining;
        while ((remaining = deadline - k_uptime_get()) > 0 &&
               upload_receive(u->sock, &rsp, rx, sizeof(rx), remaining)) {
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
                   upload_receive(u->sock, &rsp, rx, sizeof(rx), remaining)) {
                if (!upload_token_matches(&rsp, u->token, sizeof(u->token)) ||
                    coap_header_get_code(&rsp) == COAP_CODE_EMPTY) {
                    continue;
                }
                if (coap_header_get_type(&rsp) == COAP_TYPE_CON) {
                    uint8_t ack_buf[COAP_TOKEN_MAX_LEN + 4];
                    struct coap_packet ack;
                    if (coap_ack_init(&ack, &rsp, ack_buf, sizeof(ack_buf), COAP_CODE_EMPTY) == 0) {
                        (void)zsock_sendto(u->sock, ack.data, ack.offset, 0, collector, sizeof(u->collector));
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

/** Starts the request of the current block: header and options (Block1 with the block number and "more" unless it is
 * the last block, Size1 with the first block). */
static int upload_begin_block(CoapUpload *u) {
    u->id = coap_next_id();
    u->len = 0;
    int ret = coap_packet_init(&u->req, u->buf, sizeof(u->buf), COAP_VERSION_1, COAP_TYPE_CON, sizeof(u->token),
                               u->token, COAP_METHOD_POST, u->id);
    if (ret == 0) {
        ret = coap_packet_set_path(&u->req, UPLOAD_PATH);
    }
    if (ret == 0) {
        ret = coap_append_option_int(&u->req, COAP_OPTION_CONTENT_FORMAT, COAP_CONTENT_FORMAT_APP_OCTET_STREAM);
    }
    if (ret == 0 && u->blockwise) {
        ret = coap_append_block1_option(&u->req, &u->block);
        if (ret == 0 && u->block.current == 0) {
            ret = coap_append_size1_option(&u->req, &u->block);
        }
    }
    u->started = ret == 0;
    return ret;
}

/** Sends the request of the current block and waits for the answer. Returns false if the transfer cannot continue. */
static bool upload_finish_block(CoapUpload *u) {
    bool last = !u->blockwise || u->block.current + u->len >= u->block.total_size;
    u->result = upload_exchange(u, &u->req, u->id);
    u->started = false;
    if (last) {
        u->done = true;
        return u->result == COAP_RESPONSE_CODE_CHANGED;
    }
    if (u->result != COAP_RESPONSE_CODE_CONTINUE) {
        printf("Upload block %u: response %d\n", (unsigned)(u->block.current / UPLOAD_BLOCK_BYTES), u->result);
        return false;
    }
    u->block.current += u->len;
    return true;
}

/** BenchmarkWriteFn: appends the bytes to the request of the current block and sends every full block. */
static bool upload_write(void *ctx, const uint8_t *data, size_t len) {
    CoapUpload *u = (CoapUpload *)ctx;
    while (len > 0) {
        if (!u->started && (u->result = upload_begin_block(u)) < 0) {
            return false;
        }
        size_t n = UPLOAD_BLOCK_BYTES - u->len < len ? UPLOAD_BLOCK_BYTES - u->len : len;
        if ((u->len == 0 && (u->result = coap_packet_append_payload_marker(&u->req)) < 0) ||
            (u->result = coap_packet_append_payload(&u->req, data, n)) < 0) {
            return false;
        }
        u->len += n;
        data += n;
        len -= n;
        if (u->len == UPLOAD_BLOCK_BYTES && u->blockwise && !upload_finish_block(u)) {
            return false;
        }
    }
    return true;
}

static BenchmarkUploadResult upload_payload(const BenchmarkPayload *payload, const struct sockaddr_in *collector) {
    CoapUpload u = {.collector = *collector};
    memcpy(u.token, coap_next_token(), sizeof(u.token));
    u.blockwise = payload->size > UPLOAD_BLOCK_BYTES;
    coap_block_transfer_init(&u.block, UPLOAD_BLOCK, payload->size);
    u.sock = zsock_socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (u.sock < 0) {
        printf("Failed to create upload socket: %d\n", errno);
        return BENCHMARK_UPLOAD_FAILED;
    }
    bool ok = benchmark_payload_write(payload, upload_write, &u);
    if (ok && !u.done) {
        // The rest after the last full block, or the whole payload if it fits into one request (or is empty).
        ok = (u.started || (u.result = upload_begin_block(&u)) == 0) && upload_finish_block(&u);
    }
    zsock_close(u.sock);
    if (ok) {
        return BENCHMARK_UPLOAD_OK;
    }
    printf("Upload via CoAP failed (%d)\n", u.result);
    return u.result == COAP_RESPONSE_CODE_FORBIDDEN ? BENCHMARK_UPLOAD_REJECTED : BENCHMARK_UPLOAD_FAILED;
}

#elif defined(CONFIG_NET_TCP)
#define UPLOAD_TRANSPORT "TCP"
// One TCP connection per upload: <length of the payload: varint> <payload>. The collector answers with one status
// byte (0 accepted, 1 rejected: firmware of another build, 2 bad upload) and closes the connection.
#define COLLECTOR_PORT 1235
#define UPLOAD_STATUS_TIMEOUT_MS 10000

// Bytes of the upload sent so far, and whether a stall (no free network buffer) was already reported.
static size_t upload_sent;
static bool upload_stall_reported;

/** BenchmarkWriteFn: sends all bytes on the socket (ctx). */
static bool send_all(void *ctx, const uint8_t *data, size_t len) {
    int sock = *(int *)ctx;
    while (len > 0) {
        ssize_t sent = zsock_send(sock, data, len, 0);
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
        data += sent;
        len -= sent;
        upload_sent += sent;
    }
    return true;
}

static BenchmarkUploadResult upload_payload(const BenchmarkPayload *payload, const struct sockaddr_in *collector) {
    int sock = zsock_socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (sock < 0) {
        printf("Failed to create socket: %d\n", errno);
        return BENCHMARK_UPLOAD_FAILED;
    }
    int retries = 5;
    while (zsock_connect(sock, (const struct sockaddr *)collector, sizeof(*collector)) < 0) {
        printf("Connect failed: %d\n", errno);
        if (--retries == 0) {
            zsock_close(sock);
            return BENCHMARK_UPLOAD_FAILED;
        }
        k_msleep(1000);
    }
    upload_sent = 0;
    uint8_t prefix[10];
    size_t prefix_len = benchmark_varint(payload->size, prefix);
    bool ok = send_all(&sock, prefix, prefix_len) && benchmark_payload_write(payload, send_all, &sock);
    uint8_t status = 0xff;
    if (ok) {
        struct zsock_pollfd pfd = {.fd = sock, .events = ZSOCK_POLLIN};
        ok = zsock_poll(&pfd, 1, UPLOAD_STATUS_TIMEOUT_MS) > 0 && zsock_recv(sock, &status, 1, 0) == 1;
        if (!ok) {
            printf("No answer from the collector after the upload\n");
        }
    }
    zsock_close(sock);
    if (!ok) {
        return BENCHMARK_UPLOAD_FAILED;
    }
    return status == 0 ? BENCHMARK_UPLOAD_OK : status == 1 ? BENCHMARK_UPLOAD_REJECTED : BENCHMARK_UPLOAD_FAILED;
}
#endif

BenchmarkUploadResult benchmark_platform_upload(const BenchmarkPayload *payload) {
#if defined(UPLOAD_TRANSPORT)
    struct sockaddr_in collector = {0};
    collector.sin_family = AF_INET;
    collector.sin_port = htons(COLLECTOR_PORT);
    zsock_inet_pton(AF_INET, COLLECTOR_IP, &collector.sin_addr);
    printf("Uploading %u bytes to %s:%d via %s\n", (unsigned)payload->size, COLLECTOR_IP, COLLECTOR_PORT,
           UPLOAD_TRANSPORT);
    return upload_payload(payload, &collector);
#else
    (void)payload;
    return BENCHMARK_UPLOAD_NO_TRANSPORT;
#endif
}
