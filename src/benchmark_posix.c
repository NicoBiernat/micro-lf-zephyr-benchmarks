// benchmark: POSIX part (for federates on a Linux host, e.g. the Star sender on the Lighthouse VM). See
// benchmark_platform.h.
// The runtime record only has the runtime events and the startup milestones: the CPU, stack, CoAP and network
// fields stay 0 (not available; check the host's load with htop instead). The upload uses the TCP transport of the
// boards (see benchmark_zephyr.c); the collector identifies the federate by the last byte of the source address (the
// VM 192.168.0.1 -> id 1).
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <poll.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "benchmark.h"
#include "benchmark_platform.h"

#define COLLECTOR_IP "192.168.0.1"
#define COLLECTOR_PORT 1235 // TCP: <length: varint> <payload>, answered with one status byte
#define UPLOAD_STATUS_TIMEOUT_MS 10000

// The raw (not clock-synchronized) platform clock of reactor-uc, see reactor-uc/src/platform/posix/posix.c.
// It ignores its argument, so it can be called before the runtime and its platform are initialized.
instant_t PlatformPosix_get_physical_time(Platform *super);

instant_t benchmark_raw_time(void) {
    return PlatformPosix_get_physical_time(NULL);
}

static uint32_t runtime_events[RUNTIME_RECORD_EVENTS];

void benchmark_event_inc(unsigned event) {
    __atomic_fetch_add(&runtime_events[event], 1, __ATOMIC_RELAXED);
}

uint32_t benchmark_event_get(unsigned event) {
    return __atomic_load_n(&runtime_events[event], __ATOMIC_RELAXED);
}

void benchmark_platform_runtime_startup(void) {}

bool benchmark_platform_runtime_shutdown(RuntimeRecord *record) {
    (void)record;
    return false; // no CPU statistics on POSIX
}

void benchmark_platform_runtime_finish(RuntimeRecord *record) {
    (void)record; // stacks, CoAP and network counters: not available
}

/** BenchmarkWriteFn: sends all bytes on the socket (ctx). */
static bool send_all(void *ctx, const uint8_t *data, size_t len) {
    int sock = *(int *)ctx;
    while (len > 0) {
        ssize_t sent = send(sock, data, len, MSG_NOSIGNAL);
        if (sent < 0) {
            if (errno == EINTR) {
                continue;
            }
            printf("Send failed: %d\n", errno);
            return false;
        }
        if (sent == 0) {
            return false; // peer closed the connection
        }
        data += sent;
        len -= (size_t)sent;
    }
    return true;
}

BenchmarkUploadResult benchmark_platform_upload(const BenchmarkPayload *payload) {
    struct sockaddr_in collector = {0};
    collector.sin_family = AF_INET;
    collector.sin_port = htons(COLLECTOR_PORT);
    inet_pton(AF_INET, COLLECTOR_IP, &collector.sin_addr);
    printf("Uploading %u bytes to %s:%d via TCP\n", (unsigned)payload->size, COLLECTOR_IP, COLLECTOR_PORT);

    int sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (sock < 0) {
        printf("Failed to create socket: %d\n", errno);
        return BENCHMARK_UPLOAD_FAILED;
    }
    int retries = 5;
    while (connect(sock, (struct sockaddr *)&collector, sizeof(collector)) < 0) {
        printf("Connect failed: %d\n", errno);
        if (--retries == 0) {
            close(sock);
            return BENCHMARK_UPLOAD_FAILED;
        }
        sleep(1);
    }

    uint8_t prefix[10];
    size_t prefix_len = benchmark_varint(payload->size, prefix);
    bool ok = send_all(&sock, prefix, prefix_len) && benchmark_payload_write(payload, send_all, &sock);
    uint8_t status = 0xff;
    if (ok) {
        struct pollfd pfd = {.fd = sock, .events = POLLIN};
        ok = poll(&pfd, 1, UPLOAD_STATUS_TIMEOUT_MS) > 0 && recv(sock, &status, 1, 0) == 1;
        if (!ok) {
            printf("No answer from the collector after the upload\n");
        }
    }
    close(sock);
    if (!ok) {
        return BENCHMARK_UPLOAD_FAILED;
    }
    return status == 0 ? BENCHMARK_UPLOAD_OK : status == 1 ? BENCHMARK_UPLOAD_REJECTED : BENCHMARK_UPLOAD_FAILED;
}
