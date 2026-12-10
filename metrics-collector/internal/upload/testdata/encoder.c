// Encodes an upload with the firmware's encoder (src/benchmark.c) on the host, from known values, for
// TestFirmwareEncoding (firmware.bin). It also checks that the payload is produced the same way twice and in chunks
// of at most BENCHMARK_PAYLOAD_CHUNK bytes. From the template directory:
//   R=$REACTOR_UC_PATH; T=metrics-collector/internal/upload/testdata
//   gcc -std=gnu11 -Wno-format -DPLATFORM_POSIX -DFEDERATED -I$R/include -I$R/external -Isrc -o /tmp/encoder \
//       $T/encoder.c src/benchmark.c src/benchmark.pb.c $R/external/nanopb/pb_encode.c $R/external/nanopb/pb_common.c
//   /tmp/encoder $T/firmware.bin 3
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "benchmark.h"
#include "benchmark_platform.h"
#include "reactor-uc/clock_synchronization.h"

static instant_t fake_now = 0;
instant_t benchmark_raw_time(void) { return 2000000000LL; }
static uint32_t ev[RUNTIME_RECORD_EVENTS];
void benchmark_event_inc(unsigned e) { ev[e]++; }
uint32_t benchmark_event_get(unsigned e) { return ev[e]; }
void benchmark_platform_runtime_startup(void) {}
bool benchmark_platform_runtime_shutdown(RuntimeRecord *r) { r->cycles_all = 900; for (int i=0;i<THREAD_GROUPS;i++) r->cycles[i]=10*i; return true; }
void benchmark_platform_runtime_finish(RuntimeRecord *r) { for (int i=0;i<THREAD_GROUPS;i++) r->stack_used[i]=100*i; for (int i=0;i<RUNTIME_RECORD_COAP;i++) r->coap[i]=20+i; for (int i=0;i<RUNTIME_RECORD_NET;i++) r->net[i]=30+i; }

typedef struct { uint8_t *buf; size_t len, cap; size_t max_write; } Sink;
static bool sink_write(void *ctx, const uint8_t *d, size_t n) { Sink *s = ctx; if (n > BENCHMARK_PAYLOAD_CHUNK) return false; if (n > s->max_write) s->max_write = n; memcpy(s->buf + s->len, d, n); s->len += n; return true; }
static const char *out_path;
BenchmarkUploadResult benchmark_platform_upload(const BenchmarkPayload *p) {
    Sink a = {malloc(p->size), 0, p->size, 0}, b = {malloc(p->size), 0, p->size, 0};
    if (!benchmark_payload_write(p, sink_write, &a) || !benchmark_payload_write(p, sink_write, &b)) { puts("produce failed"); exit(1); }
    if (a.len != p->size || b.len != p->size || memcmp(a.buf, b.buf, a.len)) { printf("size %zu/%zu vs %zu or differs\n", a.len, b.len, p->size); exit(1); }
    FILE *f = fopen(out_path, "wb"); fwrite(a.buf, 1, a.len, f); fclose(f);
    printf("payload %zu bytes, largest write %zu\n", a.len, a.max_write);
    return BENCHMARK_UPLOAD_OK;
}

static Platform plat; static Environment env; static Scheduler sched;
static instant_t plat_time(Platform *p) { (void)p; return 12000000000LL; }
static instant_t phys(Environment *e) { (void)e; return fake_now; }
static instant_t logi(Environment *e) { (void)e; return 1000000000000LL; }
static tag_t tag_now; static tag_t cur(Scheduler *s) { (void)s; return tag_now; }

int main(int argc, char **argv) {
    out_path = argv[1];
    int n = atoi(argv[2]);
    plat.get_physical_time = plat_time; env.platform = &plat; env.get_physical_time = phys; env.get_logical_time = logi;
    sched.current_tag = cur; env.scheduler = &sched;
    record_lf_start_time();
    lf_runtime_event_observed(&env, RUNTIME_EVENT_STARTUP_CONNECTED);
    fake_now = 1000000500000LL; record_startup(&env);
    for (int i = 0; i < n; i++) new_measurement(1000000000000LL + i * 50000000LL, 1000000000000LL + i * 50000000LL + 123456 + i, 1000000000000LL + i * 50000000LL + 100000, i == 1);
    for (int i = 0; i < 5; i++) new_tardy(100 + i, 100);
    for (int i = 0; i < 200; i++) { ClockSyncRound r = {.result = i % 4, .sequence_number = i, .priority = 1, .master_neighbor_index = -1, .rtt = 200000 + i, .offset = -30000 + i, .correction = -1500}; lf_clock_sync_round_observed(&env, &r); }
    tag_now = (tag_t){1059900000000LL, 0}; fake_now = 1059900100000LL; record_shutdown_request(&env);
    tag_now = (tag_t){1060000000000LL, 1}; fake_now = 1060002000000LL; record_shutdown(&env);
    send_measurements();
    return 0;
}
