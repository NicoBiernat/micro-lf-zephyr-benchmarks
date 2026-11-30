// benchmark: platform-independent part (measurements, startup/shutdown/tardy/clock-sync records, runtime record).
// The platform part (clock, CPU statistics, upload) is in benchmark_zephyr.c and benchmark_posix.c, the interface
// between them in benchmark_platform.h.
// memory usage: 3 * 8 bytes * N_MEASUREMENTS (= 24KiB for 1000 measurements)
// The lag is not stored, it is computed in post-processing: lag = physical - logical.
#include <string.h>

#include "benchmark.h"
#include "benchmark_platform.h"
#if defined(FEDERATED)
// Not included by reactor-uc.h; only federated programs synchronize clocks.
#include "reactor-uc/clock_synchronization.h"
#endif

static instant_t logical[N_MEASUREMENTS];
static instant_t physical[N_MEASUREMENTS];
static interval_t latencies[N_MEASUREMENTS];
static size_t measurement_index = 0;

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

// Raw platform time at the start of main(), i.e. after the Zephyr kernel booted, or at the start of the process on
// POSIX, whose clock starts with the process (see record_startup).
static instant_t lf_start_time;

void record_lf_start_time(void) {
    lf_start_time = benchmark_raw_time(); // the same clock as env->platform->get_physical_time
}

// Federation startup time. record_startup(env) is called in the startup reaction of the federate and stores:
//   [0] boot_hw:          raw platform time at the start of main() (time since the platform clock started)
//   [1] startup_hw:       raw platform time in the startup reaction
//   [2] startup_physical: clock-synchronized physical time in the startup reaction
//   [3] start_time:       logical time of the startup reaction = start time of the federation
// The boot time in synchronized time is startup_physical - (startup_hw - boot_hw). It is computed from the clock
// offset at startup, because clock sync has not run yet at boot. Then:
//   boot to federation start = start_time - boot_synced
//   lag at startup           = startup_physical - start_time
static instant_t startup_record[STARTUP_RECORD_LEN];
static bool startup_recorded = false;

// CPU snapshots of the runtime record (see RuntimeRecord below).
static void runtime_record_startup(void);
static void runtime_record_shutdown(void);

void record_startup(Environment *env) {
    if (startup_recorded) {
        return; // only the first startup reaction of the federate counts
    }
    instant_t startup_hw = env->platform->get_physical_time(env->platform);
    instant_t startup_physical = env->get_physical_time(env);
    startup_record[0] = lf_start_time;
    startup_record[1] = startup_hw;
    startup_record[2] = startup_physical;
    startup_record[3] = env->get_logical_time(env);
    startup_recorded = true;
    runtime_record_startup();
}

void print_startup_record(void) {
    if (!startup_recorded) {
        printf("No startup time recorded\n");
        return;
    }
    instant_t boot_synced = startup_record[2] - (startup_record[1] - startup_record[0]);
    printf("Startup: boot_hw=%lld startup_hw=%lld startup_physical=%lld start_time=%lld\n",
           (long long)startup_record[0], (long long)startup_record[1], (long long)startup_record[2],
           (long long)startup_record[3]);
    printf("Startup: boot to federation start=%lld ns, lag at startup=%lld ns\n",
           (long long)(startup_record[3] - boot_synced), (long long)(startup_record[2] - startup_record[3]));
}

// Federation shutdown. record_shutdown(env) is called in the shutdown reaction of the federate and stores:
//   [0] shutdown_hw:        raw platform time in the shutdown reaction
//   [1] shutdown_physical:  clock-synchronized physical time in the shutdown reaction
//   [2] shutdown_time:      logical time of the shutdown tag
//   [3] shutdown_microstep: microstep of the shutdown tag
// record_shutdown_request(env) is called directly before env->request_shutdown() and stores:
//   [4] request_physical:   clock-synchronized physical time of the request
//   [5] request_time:       logical time of the request
//   [6] request_microstep:  microstep of the request
// [4..6] are NEVER if this federate did not request the shutdown (e.g. @timeout or a request of another federate).
// All federates should shut down at the same tag; a different tag shows an inconsistent shutdown (the announcement
// arrived after the federate had already passed the requested tag). The time from the request to the shutdown
// reaction of every federate (shutdown_physical - request_physical of the requesting federate) is the propagation
// time of the shutdown announcement. Only the first call of each function counts.
static instant_t shutdown_record[SHUTDOWN_RECORD_LEN] = {0, 0, 0, 0, NEVER, NEVER, NEVER};
static bool shutdown_recorded = false;
static bool shutdown_requested = false;

void record_shutdown_request(Environment *env) {
    if (shutdown_requested) {
        return;
    }
    tag_t tag = env->scheduler->current_tag(env->scheduler);
    shutdown_record[4] = env->get_physical_time(env);
    shutdown_record[5] = tag.time;
    shutdown_record[6] = tag.microstep;
    shutdown_requested = true;
}

void record_shutdown(Environment *env) {
    if (shutdown_recorded) {
        return;
    }
    instant_t shutdown_hw = env->platform->get_physical_time(env->platform);
    instant_t shutdown_physical = env->get_physical_time(env);
    tag_t tag = env->scheduler->current_tag(env->scheduler);
    shutdown_record[0] = shutdown_hw;
    shutdown_record[1] = shutdown_physical;
    shutdown_record[2] = tag.time;
    shutdown_record[3] = tag.microstep;
    shutdown_recorded = true;
    runtime_record_shutdown();
}

void print_shutdown_record(void) {
    if (!shutdown_recorded) {
        printf("No shutdown time recorded\n");
        return;
    }
    printf("Shutdown: shutdown_hw=%lld shutdown_physical=%lld tag=(%lld, %lld), lag at shutdown=%lld ns\n",
           (long long)shutdown_record[0], (long long)shutdown_record[1], (long long)shutdown_record[2],
           (long long)shutdown_record[3], (long long)(shutdown_record[1] - shutdown_record[2]));
    if (shutdown_requested) {
        printf("Shutdown: requested at tag=(%lld, %lld), request to shutdown reaction=%lld ns\n",
               (long long)shutdown_record[5], (long long)shutdown_record[6],
               (long long)(shutdown_record[1] - shutdown_record[4]));
    }
}

// Tardy (STP-violating) inputs, see new_tardy in benchmark.h. tardy_count counts every call, tardiness stores the
// tardiness (logical time - intended time) of the first N_TARDY calls.
#if N_TARDY > 0
static interval_t tardiness[N_TARDY];
#else
static interval_t *tardiness = NULL;
#endif
static uint32_t tardy_count = 0;

void new_tardy(instant_t logical_time, instant_t intended_time) {
#if N_TARDY > 0
    if (tardy_count < N_TARDY) {
        tardiness[tardy_count] = logical_time - intended_time;
    }
#else
    (void)logical_time;
    (void)intended_time;
#endif
    if (tardy_count < UINT32_MAX) {
        tardy_count++;
    }
}

/** Number of stored tardiness values (at most N_TARDY). */
static size_t tardy_stored(void) {
    return tardy_count < N_TARDY ? tardy_count : N_TARDY;
}

// Clock synchronization. reactor-uc calls lf_clock_sync_round_observed at the end of every clock-sync round of a
// federate that synchronizes with a master (not on the grandmaster). One ClockSyncRecord is stored per round:
// the first N_CLOCK_SYNC_HEAD rounds (convergence) are always kept, the remaining slots form a ring buffer with the
// most recent rounds. clock_sync_rounds counts all rounds. Before the upload, the ring is rotated into
// chronological order. Gaps are visible in the sequence numbers.
// ClockSyncRecord: see benchmark_platform.h.

#if N_CLOCK_SYNC > 0
static ClockSyncRecord clock_sync_records[N_CLOCK_SYNC];
#else
static ClockSyncRecord *clock_sync_records = NULL;
#endif
static uint32_t clock_sync_rounds = 0;

#if defined(FEDERATED)
static int32_t saturate_int32(interval_t value) {
    if (value > INT32_MAX) {
        return INT32_MAX;
    }
    if (value < INT32_MIN) {
        return INT32_MIN;
    }
    return (int32_t)value;
}

// Overrides the weak hook of reactor-uc (federated builds only; without it, no rounds are recorded).
void lf_clock_sync_round_observed(Environment *env, const ClockSyncRound *round) {
#if N_CLOCK_SYNC > 0
    const uint32_t head = N_CLOCK_SYNC_HEAD < N_CLOCK_SYNC ? N_CLOCK_SYNC_HEAD : N_CLOCK_SYNC;
    uint32_t i = clock_sync_rounds;
    uint32_t slot;
    if (i < head) {
        slot = i;
    } else if (head < N_CLOCK_SYNC) {
        slot = head + (i - head) % (N_CLOCK_SYNC - head);
    } else {
        slot = N_CLOCK_SYNC; // only a head, no ring: keep the first rounds
    }
    if (slot < N_CLOCK_SYNC) {
        ClockSyncRecord *r = &clock_sync_records[slot];
        r->hw_time = env->platform->get_physical_time(env->platform);
        r->synced_time = env->get_physical_time(env);
        r->offset = round->offset;
        r->rtt = saturate_int32(round->rtt);
        r->correction = saturate_int32(round->correction);
        r->sequence_number = (uint32_t)round->sequence_number;
        r->result = (uint8_t)round->result;
        r->priority = round->priority >= 0 && round->priority < 255 ? (uint8_t)round->priority : 255;
        r->master_index = (int16_t)round->master_neighbor_index;
    }
#else
    (void)env;
    (void)round;
#endif
    if (clock_sync_rounds < UINT32_MAX) {
        clock_sync_rounds++;
    }
}
#endif

/** Number of stored clock-sync records (at most N_CLOCK_SYNC). */
static size_t clock_sync_stored(void) {
    return clock_sync_rounds < N_CLOCK_SYNC ? clock_sync_rounds : N_CLOCK_SYNC;
}

static void reverse_records(ClockSyncRecord *records, size_t length) {
    for (size_t i = 0; i < length / 2; i++) {
        ClockSyncRecord tmp = records[i];
        records[i] = records[length - 1 - i];
        records[length - 1 - i] = tmp;
    }
}

/** Rotate the ring part of the records into chronological order. Call once, after the runtime terminated. */
static void clock_sync_records_in_order(void) {
#if N_CLOCK_SYNC > 0
    const uint32_t head = N_CLOCK_SYNC_HEAD < N_CLOCK_SYNC ? N_CLOCK_SYNC_HEAD : N_CLOCK_SYNC;
    const uint32_t ring = N_CLOCK_SYNC - head;
    if (ring == 0 || clock_sync_rounds <= N_CLOCK_SYNC) {
        return; // the ring has not wrapped around
    }
    // The oldest ring entry is the one that will be overwritten next.
    uint32_t oldest = (clock_sync_rounds - head) % ring;
    ClockSyncRecord *r = &clock_sync_records[head];
    // Left rotation by `oldest` with three reversals, in place.
    reverse_records(r, oldest);
    reverse_records(r + oldest, ring - oldest);
    reverse_records(r, ring);
#endif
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
    printf("Tardy inputs: %u", (unsigned)tardy_count);
    if (tardy_stored() > 0) {
        printf("Tardiness:");
        _print_measurements(tardiness, tardy_stored());
    }
    printf("Clock-sync rounds: %u (%u stored)", (unsigned)clock_sync_rounds, (unsigned)clock_sync_stored());
    for (size_t i = 0; i < clock_sync_stored(); i++) {
        const ClockSyncRecord *r = &clock_sync_records[i];
        printf("Clock sync #%u: result=%u offset=%lld rtt=%d correction=%d synced=%lld", (unsigned)r->sequence_number,
               (unsigned)r->result, (long long)r->offset, (int)r->rtt, (int)r->correction, (long long)r->synced_time);
    }
}


// Runtime summary: one fixed-size record per federate (RuntimeRecord, 264 bytes, see benchmark_platform.h),
// independent of the number of neighbors. It shows what the log shows during the dry runs, also when logging is off:
//   events:       how often reactor-uc reported each RuntimeEvent (dropped messages and events, startup milestones),
//                 counted by lf_runtime_event_observed below
//   milestone_hw: raw platform time of the startup milestones (connected, handshake completed, start time
//                 negotiated), same clock as boot_hw in the startup record, NEVER if not reached
//   cycles:       CPU cycles per thread group between the startup and the shutdown reaction (Zephyr's thread
//                 runtime statistics); cycles_all is the total of the CPU in that interval (idle included)
//   stack_used:   highest stack use per thread group (bytes, the largest of the group's threads)
//   coap:         CoapUdpIpChannel_get_total_stats at the upload (all CoAP channels together, 0 without CoAP)
//   net:          Zephyr network statistics at the upload (0 without CONFIG_NET_STATISTICS_USER_API)
// cycles, stack_used, coap and net come from the platform part. On POSIX they stay 0 (not available; the analysis
// reads the platform of each federate from build.json).
_Static_assert(RUNTIME_RECORD_EVENTS == RUNTIME_EVENT_COUNT, "update RuntimeRecord and the metrics-collector");

static RuntimeRecord runtime_record = {
    .milestone_hw = {NEVER, NEVER, NEVER},
};
static bool runtime_cycles_recorded = false;

// Overrides the weak hook of reactor-uc. Called from the runtime and from the network channels' threads, so it only
// counts (atomically) and reads the clock.
void lf_runtime_event_observed(Environment *env, RuntimeEvent event) {
    (void)env;
    if ((unsigned)event >= RUNTIME_RECORD_EVENTS) {
        return;
    }
    benchmark_event_inc((unsigned)event);
    if (event >= RUNTIME_EVENT_STARTUP_CONNECTED) {
        size_t i = event - RUNTIME_EVENT_STARTUP_CONNECTED;
        if (i < RUNTIME_RECORD_MILESTONES && runtime_record.milestone_hw[i] == NEVER) {
            runtime_record.milestone_hw[i] = benchmark_raw_time();
        }
    }
}

/** Called in record_startup: start of the CPU interval. */
static void runtime_record_startup(void) {
    benchmark_platform_runtime_startup();
}

/** Called in record_shutdown: CPU cycles from the startup reaction to the shutdown reaction. */
static void runtime_record_shutdown(void) {
    runtime_cycles_recorded = benchmark_platform_runtime_shutdown(&runtime_record);
}

/** Fill in the counters that are read at the end (events, stacks, CoAP, network) before the upload. */
static void runtime_record_finish(void) {
    runtime_record.version = RUNTIME_RECORD_VERSION;
    runtime_record.num_events = RUNTIME_RECORD_EVENTS;
    for (unsigned i = 0; i < RUNTIME_RECORD_EVENTS; i++) {
        runtime_record.events[i] = benchmark_event_get(i);
    }
    benchmark_platform_runtime_finish(&runtime_record);
}

static void print_runtime_record(void) {
    const RuntimeRecord *r = &runtime_record;
    printf("Runtime events:");
    for (int i = 0; i < RUNTIME_RECORD_EVENTS; i++) {
        printf(" %u", (unsigned)r->events[i]);
    }
    printf("\nRuntime: milestones hw %lld %lld %lld; cycles all %llu (%s)\n", (long long)r->milestone_hw[0],
           (long long)r->milestone_hw[1], (long long)r->milestone_hw[2], (unsigned long long)r->cycles_all,
           runtime_cycles_recorded ? "startup to shutdown" : "not recorded");
}

// Build id of the configuration (set by build_benchmark.sh via CMake, see build.json), uploaded first, so the
// metrics-collector can reject results of firmware from another build. 0: built without build_benchmark.sh.
#ifndef BENCHMARK_BUILD_ID
#define BENCHMARK_BUILD_ID 0u
#endif

static void upload_data(BenchmarkUpload *u) {
    u->build_id = (uint32_t)BENCHMARK_BUILD_ID;
    u->count = (uint32_t)measurement_index;
    u->logical = logical;
    u->physical = physical;
    u->latencies = latencies;
    u->tardy_total = tardy_count;
    u->tardy_stored = (uint32_t)tardy_stored();
    u->tardiness = tardiness;
    u->clock_sync_total = clock_sync_rounds;
    u->clock_sync_stored = (uint32_t)clock_sync_stored();
    u->clock_sync = clock_sync_records;
    u->startup = startup_recorded ? startup_record : NULL;
    u->shutdown = shutdown_recorded ? shutdown_record : NULL;
    u->runtime = &runtime_record;
}

// Header words of the TCP upload (little-endian on both platforms; checked in benchmark_tcp_segments).
static uint32_t tcp_words[8];

size_t benchmark_tcp_segments(const BenchmarkUpload *u, BenchmarkSegment seg[BENCHMARK_TCP_SEGMENTS]) {
    const uint16_t endian = 1;
    if (*(const uint8_t *)&endian != 1) {
        return 0; // big-endian host: the collector expects little-endian values (never the case on our platforms)
    }
    const size_t len = u->count * sizeof(instant_t);
    tcp_words[0] = u->build_id;
    tcp_words[1] = u->count;
    tcp_words[2] = u->tardy_total;
    tcp_words[3] = u->tardy_stored;
    tcp_words[4] = u->clock_sync_total;
    tcp_words[5] = u->clock_sync_stored;
    tcp_words[6] = (uint32_t)sizeof(RuntimeRecord);
    tcp_words[7] = RUNTIME_RECORD_MAGIC;
    size_t n = 0;
    seg[n++] = (BenchmarkSegment){&tcp_words[0], 2 * sizeof(uint32_t)}; // build id, count
    seg[n++] = (BenchmarkSegment){u->logical, len};
    seg[n++] = (BenchmarkSegment){u->physical, len};
    seg[n++] = (BenchmarkSegment){u->latencies, len};
    seg[n++] = (BenchmarkSegment){&tcp_words[2], 2 * sizeof(uint32_t)}; // tardy count, stored
    seg[n++] = (BenchmarkSegment){u->tardiness, u->tardy_stored * sizeof(interval_t)};
    seg[n++] = (BenchmarkSegment){&tcp_words[4], 2 * sizeof(uint32_t)}; // clock-sync rounds, stored
    seg[n++] = (BenchmarkSegment){u->clock_sync, u->clock_sync_stored * sizeof(ClockSyncRecord)};
    if (u->startup != NULL) {
        seg[n++] = (BenchmarkSegment){u->startup, STARTUP_RECORD_LEN * sizeof(instant_t)};
    }
    if (u->shutdown != NULL) {
        seg[n++] = (BenchmarkSegment){u->shutdown, SHUTDOWN_RECORD_LEN * sizeof(instant_t)};
    }
    seg[n++] = (BenchmarkSegment){u->runtime, sizeof(RuntimeRecord)};
    seg[n++] = (BenchmarkSegment){&tcp_words[6], 2 * sizeof(uint32_t)}; // runtime record length, magic
    return n;
}

void send_measurements() {
    clock_sync_records_in_order();
    runtime_record_finish();
    print_runtime_record();
    print_startup_record();
    print_shutdown_record();
    printf("Tardy inputs: %u (%u tardiness values stored)\n", (unsigned)tardy_count, (unsigned)tardy_stored());
    printf("Clock-sync rounds: %u (%u stored)\n", (unsigned)clock_sync_rounds, (unsigned)clock_sync_stored());

    BenchmarkUpload upload;
    upload_data(&upload);
    bool attempted = false;
    bool ok = benchmark_platform_upload(&upload, &attempted); // prints "Uploading ... via <transport>"
    if (!attempted) {
        printf("No upload transport, printing the measurements instead of uploading them\n");
        print_measurements();
    } else if (ok) {
        printf("Uploaded measurements\n");
    } else {
        printf("Uploading measurements failed\n");
    }
}
