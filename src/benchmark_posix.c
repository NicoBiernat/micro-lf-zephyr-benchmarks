// benchmark: POSIX part (for federates on a Linux host, e.g. the Star sender on the Lighthouse VM). See
// benchmark_platform.h.
// The runtime record only has the runtime events and the startup milestones: the CPU, stack, CoAP and network
// fields stay 0 (not available; check the host's load with htop instead). The upload uses the TCP format of the
// boards, so the metrics-collector needs no changes; it identifies the federate by the last byte of the source
// address (the VM 192.168.0.1 -> id 1).
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "benchmark.h"
#include "benchmark_platform.h"

#define COLLECTOR_IP "192.168.0.1"
#define COLLECTOR_PORT 1234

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

static bool send_all(int sock, const void *buf, size_t len) {
    const uint8_t *ptr = (const uint8_t *)buf;
    size_t sent_total = 0;
    while (len > 0) {
        ssize_t sent = send(sock, ptr, len, MSG_NOSIGNAL);
        if (sent < 0) {
            if (errno == EINTR) {
                continue;
            }
            printf("Send failed: %d after %u bytes\n", errno, (unsigned)sent_total);
            return false;
        }
        if (sent == 0) {
            return false; // peer closed the connection
        }
        ptr += sent;
        len -= (size_t)sent;
        sent_total += (size_t)sent;
    }
    return true;
}

bool benchmark_platform_upload(const BenchmarkUpload *upload, bool *attempted) {
    *attempted = true;
    struct sockaddr_in collector = {0};
    collector.sin_family = AF_INET;
    collector.sin_port = htons(COLLECTOR_PORT);
    inet_pton(AF_INET, COLLECTOR_IP, &collector.sin_addr);
    printf("Uploading %u measurements (build id %u) to %s:%d via TCP\n", (unsigned)upload->count,
           (unsigned)upload->build_id, COLLECTOR_IP, COLLECTOR_PORT);

    int sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (sock < 0) {
        printf("Failed to create socket: %d\n", errno);
        return false;
    }
    int retries = 5;
    while (connect(sock, (struct sockaddr *)&collector, sizeof(collector)) < 0) {
        printf("Connect failed: %d\n", errno);
        if (--retries == 0) {
            close(sock);
            return false;
        }
        sleep(1);
    }

    BenchmarkSegment seg[BENCHMARK_TCP_SEGMENTS];
    size_t n = benchmark_tcp_segments(upload, seg);
    bool ok = n > 0;
    for (size_t i = 0; ok && i < n; i++) {
        ok = send_all(sock, seg[i].data, seg[i].len);
    }
    shutdown(sock, SHUT_RDWR);
    close(sock);
    return ok;
}
