// benchmark: platform-independent part (measurements, startup/shutdown/tardy/clock-sync records, runtime record).
// The platform part (clock, CPU statistics, upload) is in benchmark_zephyr.c and benchmark_posix.c, the interface
// between them in benchmark_platform.h.
// memory usage: (3 * 8 + 1) bytes * N_MEASUREMENTS (= 25 KB for 1000 measurements)
// The lag is not stored, it is computed in post-processing: lag = physical - logical.
#include <string.h>

#include "benchmark.h"
#include "benchmark_platform.h"
#include "benchmark.pb.h"
#include <nanopb/pb_encode.h>
#if defined(FEDERATED)
// Not included by reactor-uc.h; only federated programs synchronize clocks.
#include "reactor-uc/clock_synchronization.h"
#endif

static instant_t logical[N_MEASUREMENTS];
static instant_t physical[N_MEASUREMENTS];
static interval_t latencies[N_MEASUREMENTS];
// Per measurement: was the input that produced it tardy? One byte each (0 or 1), uploaded as a packed repeated bool,
// whose encoding is exactly these bytes.
static bool tardy_flags[N_MEASUREMENTS];
static size_t measurement_index = 0;

bool new_measurement(instant_t logical_time, instant_t physical_time, instant_t physical_time_at_start, bool tardy) {
    if (measurement_index >= N_MEASUREMENTS) {
        return false;
    }
    logical[measurement_index] = logical_time;
    physical[measurement_index] = physical_time;
    latencies[measurement_index] = physical_time - physical_time_at_start;
    tardy_flags[measurement_index] = tardy;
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


// Runtime summary: one fixed-size record per federate (RuntimeRecord, see benchmark_platform.h),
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

// Build id of the configuration (set by build_benchmark.sh via CMake, see build.json), uploaded with the
// measurements, so the metrics-collector can reject results of firmware from another build. 0: built without
// build_benchmark.sh.
#ifndef BENCHMARK_BUILD_ID
#define BENCHMARK_BUILD_ID 0u
#endif

// ---- Upload: everything as one lfbench.Upload message (proto/benchmark.proto), encoded with nanopb ----
// The message is never stored as a whole: the measurement, tardiness and clock-sync arrays are encoded by callbacks
// straight from the arrays above, and the encoded bytes go straight to the transport (BenchmarkPayload). The
// transport may produce the payload more than once (its size first, then a retry), the bytes are the same each time.

typedef struct {
    const int64_t *values;
    size_t count;
} Int64Array;

typedef struct {
    lfbench_Upload message; // the scalar fields and the small records; the arrays are callbacks
    Int64Array logical, physical, latency, tardiness;
    const ClockSyncRecord *clock_sync;
    size_t clock_sync_count;
} UploadSource;

/** Writes the values of `a`, as sfixed64 (fixed) or sint64. */
static bool encode_int64_values(pb_ostream_t *stream, const Int64Array *a, bool fixed) {
    for (size_t i = 0; i < a->count; i++) {
        if (!(fixed ? pb_encode_fixed64(stream, &a->values[i]) : pb_encode_svarint(stream, a->values[i]))) {
            return false;
        }
    }
    return true;
}

/** A repeated int64 field as a packed field: tag, length, values (the length from a sizing pass). */
static bool encode_packed_int64(pb_ostream_t *stream, const pb_field_iter_t *field, const Int64Array *a, bool fixed) {
    if (a->count == 0) {
        return true; // an empty repeated field is not encoded
    }
    pb_ostream_t sizing = PB_OSTREAM_SIZING;
    return encode_int64_values(&sizing, a, fixed) && pb_encode_tag(stream, PB_WT_STRING, field->tag) &&
           pb_encode_varint(stream, sizing.bytes_written) && encode_int64_values(stream, a, fixed);
}

static bool encode_sfixed64_array(pb_ostream_t *stream, const pb_field_iter_t *field, void *const *arg) {
    return encode_packed_int64(stream, field, (const Int64Array *)*arg, true);
}

static bool encode_sint64_array(pb_ostream_t *stream, const pb_field_iter_t *field, void *const *arg) {
    return encode_packed_int64(stream, field, (const Int64Array *)*arg, false);
}

/** Packed repeated bool: every value is a one-byte varint (0 or 1), so the field is the array of bytes itself. */
static bool encode_tardy_flags(pb_ostream_t *stream, const pb_field_iter_t *field, void *const *arg) {
    (void)arg;
    if (measurement_index == 0) {
        return true;
    }
    return pb_encode_tag(stream, PB_WT_STRING, field->tag) &&
           pb_encode_string(stream, (const pb_byte_t *)tardy_flags, measurement_index);
}

/** The clock-sync records as repeated lfbench.ClockSyncRound submessages. */
static bool encode_clock_sync(pb_ostream_t *stream, const pb_field_iter_t *field, void *const *arg) {
    const UploadSource *src = (const UploadSource *)*arg;
    for (size_t i = 0; i < src->clock_sync_count; i++) {
        const ClockSyncRecord *r = &src->clock_sync[i];
        lfbench_ClockSyncRound round = {
            .hw_time = r->hw_time,
            .synced_time = r->synced_time,
            .offset = r->offset,
            .rtt = r->rtt,
            .correction = r->correction,
            .sequence_number = r->sequence_number,
            .result = r->result,
            .priority = r->priority,
            .master_index = r->master_index,
        };
        if (!pb_encode_tag_for_field(stream, field) ||
            !pb_encode_submessage(stream, lfbench_ClockSyncRound_fields, &round)) {
            return false;
        }
    }
    return true;
}

#define COPY_ARRAY(dst, dst_count, src)                                                                               \
    do {                                                                                                               \
        _Static_assert(sizeof(dst) == sizeof(src), "array size differs from proto/benchmark.options");               \
        memcpy(dst, src, sizeof(src));                                                                                 \
        dst_count = sizeof(src) / sizeof((src)[0]);                                                                    \
    } while (0)

/** Fills u with everything that is uploaded. Call after the runtime terminated. */
static void upload_source_init(UploadSource *u) {
    lfbench_Upload *m = &u->message;
    *m = (lfbench_Upload)lfbench_Upload_init_zero;
    m->build_id = (uint32_t)BENCHMARK_BUILD_ID;

    u->logical = (Int64Array){logical, measurement_index};
    u->physical = (Int64Array){physical, measurement_index};
    u->latency = (Int64Array){latencies, measurement_index};
    m->logical = (pb_callback_t){.funcs.encode = encode_sfixed64_array, .arg = &u->logical};
    m->physical = (pb_callback_t){.funcs.encode = encode_sfixed64_array, .arg = &u->physical};
    m->latency = (pb_callback_t){.funcs.encode = encode_sint64_array, .arg = &u->latency};
    m->tardy = (pb_callback_t){.funcs.encode = encode_tardy_flags, .arg = NULL};

    m->tardy_total = tardy_count;
    u->tardiness = (Int64Array){tardiness, tardy_stored()};
    m->tardiness = (pb_callback_t){.funcs.encode = encode_sint64_array, .arg = &u->tardiness};

    m->clock_sync_total = clock_sync_rounds;
    u->clock_sync = clock_sync_records;
    u->clock_sync_count = clock_sync_stored();
    m->clock_sync = (pb_callback_t){.funcs.encode = encode_clock_sync, .arg = u};

    if (startup_recorded) {
        m->has_startup = true;
        m->startup = (lfbench_Startup){.boot_hw = startup_record[0],
                                       .startup_hw = startup_record[1],
                                       .startup_physical = startup_record[2],
                                       .start_time = startup_record[3]};
    }
    if (shutdown_recorded) {
        m->has_shutdown = true;
        m->shutdown = (lfbench_Shutdown){.shutdown_hw = shutdown_record[0],
                                         .shutdown_physical = shutdown_record[1],
                                         .shutdown_time = shutdown_record[2],
                                         .shutdown_microstep = (uint32_t)shutdown_record[3]};
        if (shutdown_requested) {
            m->shutdown.has_request = true;
            m->shutdown.request = (lfbench_ShutdownRequest){.physical = shutdown_record[4],
                                                            .time = shutdown_record[5],
                                                            .microstep = (uint32_t)shutdown_record[6]};
        }
    }

    const RuntimeRecord *r = &runtime_record;
    lfbench_Runtime *rt = &m->runtime;
    m->has_runtime = true;
    COPY_ARRAY(rt->events, rt->events_count, r->events);
    COPY_ARRAY(rt->milestones, rt->milestones_count, r->milestone_hw);
    rt->cycles_all = r->cycles_all;
    COPY_ARRAY(rt->cycles, rt->cycles_count, r->cycles);
    COPY_ARRAY(rt->stack_used, rt->stack_used_count, r->stack_used);
    COPY_ARRAY(rt->coap, rt->coap_count, r->coap);
    COPY_ARRAY(rt->net, rt->net_count, r->net);
}

// The output stream of the encoder: collects the bytes in chunks of BENCHMARK_PAYLOAD_CHUNK (nanopb writes a few
// bytes at a time) and hands them to the transport.
typedef struct {
    BenchmarkWriteFn write;
    void *ctx;
    uint8_t chunk[BENCHMARK_PAYLOAD_CHUNK];
    size_t len;
} PayloadStream;

static bool payload_flush(PayloadStream *p) {
    bool ok = p->len == 0 || p->write(p->ctx, p->chunk, p->len);
    p->len = 0;
    return ok;
}

static bool payload_stream_callback(pb_ostream_t *stream, const pb_byte_t *buf, size_t count) {
    PayloadStream *p = (PayloadStream *)stream->state;
    while (count > 0) {
        size_t n = sizeof(p->chunk) - p->len < count ? sizeof(p->chunk) - p->len : count;
        memcpy(p->chunk + p->len, buf, n);
        p->len += n;
        buf += n;
        count -= n;
        if (p->len == sizeof(p->chunk) && !payload_flush(p)) {
            return false;
        }
    }
    return true;
}

static bool upload_produce(const void *source, BenchmarkWriteFn write, void *ctx) {
    PayloadStream p = {.write = write, .ctx = ctx, .len = 0};
    pb_ostream_t stream = {.callback = payload_stream_callback, .state = &p, .max_size = SIZE_MAX, .bytes_written = 0};
    const UploadSource *u = (const UploadSource *)source;
    if (!pb_encode(&stream, lfbench_Upload_fields, &u->message)) {
        printf("Encoding the upload failed: %s\n", PB_GET_ERROR(&stream));
        return false;
    }
    return payload_flush(&p);
}

size_t benchmark_varint(uint64_t value, uint8_t out[10]) {
    size_t n = 0;
    do {
        out[n] = (uint8_t)(value & 0x7f);
        value >>= 7;
        if (value != 0) {
            out[n] |= 0x80;
        }
        n++;
    } while (value != 0);
    return n;
}

// Attempts of the whole upload. Each transport already retransmits lost packets (CoAP: confirmable requests, TCP),
// so another attempt only helps after a broken connection or a collector that was not running yet. The collector
// saves a repeated upload only once.
#define UPLOAD_ATTEMPTS 3

void send_measurements() {
    clock_sync_records_in_order();
    runtime_record_finish();
    print_runtime_record();
    print_startup_record();
    print_shutdown_record();
    printf("Tardy inputs: %u (%u tardiness values stored)\n", (unsigned)tardy_count, (unsigned)tardy_stored());
    printf("Clock-sync rounds: %u (%u stored)\n", (unsigned)clock_sync_rounds, (unsigned)clock_sync_stored());

    UploadSource source; // on the stack (~400 bytes): the main thread's stack is free again after lf_start()
    upload_source_init(&source);
    size_t size;
    if (!pb_get_encoded_size(&size, lfbench_Upload_fields, &source.message)) {
        printf("Encoding the upload failed\n");
        print_measurements();
        return;
    }
    BenchmarkPayload payload = {.size = size, .produce = upload_produce, .source = &source};
    printf("Uploading %u measurements (build id %u, %u bytes)\n", (unsigned)measurement_index,
           (unsigned)BENCHMARK_BUILD_ID, (unsigned)size);
    BenchmarkUploadResult result = BENCHMARK_UPLOAD_FAILED;
    for (int attempt = 1; attempt <= UPLOAD_ATTEMPTS && result == BENCHMARK_UPLOAD_FAILED; attempt++) {
        result = benchmark_platform_upload(&payload); // prints the transport
        if (result == BENCHMARK_UPLOAD_FAILED) {
            printf("Upload attempt %d/%d failed\n", attempt, UPLOAD_ATTEMPTS);
        }
    }
    switch (result) {
    case BENCHMARK_UPLOAD_OK:
        printf("Uploaded measurements\n");
        break;
    case BENCHMARK_UPLOAD_REJECTED:
        printf("The metrics-collector rejected the upload (firmware of another build?)\n");
        break;
    case BENCHMARK_UPLOAD_NO_TRANSPORT:
        printf("No upload transport, printing the measurements instead of uploading them\n");
        print_measurements();
        break;
    default:
        printf("Uploading measurements failed\n");
        break;
    }
}
