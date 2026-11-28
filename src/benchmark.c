// benchmark
// memory usage: 3 * 8 bytes * N_MEASUREMENTS (= 24KiB for 1000 measurements)
// The lag is not stored, it is computed in post-processing: lag = physical - logical.
#include <zephyr/version.h>
#include <zephyr/net/socket.h>
#if defined(CONFIG_COAP)
#include <zephyr/net/coap.h>
#endif

#include <string.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>

#include "benchmark.h"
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

// The raw (not clock-synchronized) platform clock of reactor-uc, see reactor-uc/src/platform/zephyr/zephyr.c.
// It ignores its argument, so it can be called before the runtime and its platform are initialized.
// Using the same function guarantees that boot time and startup time are read from the same clock.
instant_t PlatformZephyr_get_physical_time(Platform *super);

// Raw platform time at the start of main(), i.e. after the Zephyr kernel booted (see record_startup).
static instant_t lf_start_time;

void record_lf_start_time(void) {
    lf_start_time = PlatformZephyr_get_physical_time(NULL);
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
#define STARTUP_RECORD_LEN 4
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
#define SHUTDOWN_RECORD_LEN 7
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
// Little-endian layout (40 bytes), must match clockSyncRecordBytes in metrics-collector/main.go.
typedef struct {
    int64_t hw_time;      // raw platform time when the round finished (monotonic, never stepped)
    int64_t synced_time;  // clock-synchronized physical time when the round finished (after the correction)
    int64_t offset;       // measured offset to the master before the correction (0 if discarded)
    int32_t rtt;          // round-trip time, saturated to int32 (negative if discarded)
    int32_t correction;   // servo output in ppb (0 unless the clock was adjusted)
    uint32_t sequence_number;
    uint8_t result;       // ClockSyncRoundResult: 0 adjusted, 1 stepped, 2 step failed, 3 discarded
    uint8_t priority;     // hops to the grandmaster (255 if unknown)
    int16_t master_index; // neighbor index of the master
} ClockSyncRecord;
_Static_assert(sizeof(ClockSyncRecord) == 40, "ClockSyncRecord must be 40 bytes (see metrics-collector)");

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

// Runtime summary: one fixed-size record per federate (RuntimeRecord, 264 bytes, plus 80 bytes for the CPU snapshot at
// startup), independent of the number of neighbors. It shows what the log shows during the dry runs, also when
// logging is off:
//   events:       how often reactor-uc reported each RuntimeEvent (dropped messages and events, startup milestones),
//                 counted by lf_runtime_event_observed below
//   milestone_hw: raw platform time of the startup milestones (connected, handshake completed, start time
//                 negotiated), same clock as boot_hw in the startup record, NEVER if not reached
//   cycles:       CPU cycles per thread group between the startup and the shutdown reaction (Zephyr's thread
//                 runtime statistics); cycles_all is the total of the CPU in that interval (idle included)
//   stack_used:   highest stack use per thread group (bytes, the largest of the group's threads)
//   coap:         CoapUdpIpChannel_get_total_stats at the upload (all CoAP channels together, 0 without CoAP)
//   net:          Zephyr network statistics at the upload (0 without CONFIG_NET_STATISTICS_USER_API)
// Needs CONFIG_THREAD_RUNTIME_STATS, CONFIG_THREAD_MONITOR, CONFIG_THREAD_STACK_INFO, CONFIG_INIT_STACKS and
// CONFIG_THREAD_NAME (see prj.conf); without them, cycles and stack_used stay 0.
#define RUNTIME_RECORD_VERSION 1
#define RUNTIME_RECORD_MAGIC 0x31544e52u // "RNT1" little-endian, ends the TCP upload if the runtime record is sent
#define RUNTIME_RECORD_EVENTS 12
#define RUNTIME_RECORD_MILESTONES 3
#define RUNTIME_RECORD_COAP 10
#define RUNTIME_RECORD_NET 7

// Thread groups, by thread name (see runtime_thread_group). The metrics-collector names the columns in this order.
enum {
    THREAD_GROUP_MAIN,        // "main": the reactor-uc runtime (scheduler, reactions, coordination protocols)
    THREAD_GROUP_IDLE,        // "idle"
    THREAD_GROUP_LOGGING,     // "logging": deferred log processing (incl. the network log backend)
    THREAD_GROUP_NET_RX,      // "rx_q[...]": network RX queue
    THREAD_GROUP_NET_TX,      // "tx_q[...]": network TX queue
    THREAD_GROUP_ETH,         // "eth_...": Ethernet driver (W5500)
    THREAD_GROUP_COAP_SERVER, // "coap_server...": Zephyr's CoAP server (incoming CoAP requests)
    THREAD_GROUP_COAP_CLIENT, // "lf_coap_client": client thread of the CoAP channel (ACKs, retransmissions)
    THREAD_GROUP_OTHER,       // every other thread (system work queue, net_mgmt, TCP channel workers, monitors)
    THREAD_GROUPS,
};

typedef struct {
    uint32_t version;                                  // RUNTIME_RECORD_VERSION
    uint32_t num_events;                               // RUNTIME_RECORD_EVENTS
    uint32_t events[RUNTIME_RECORD_EVENTS];            // count per RuntimeEvent
    int64_t milestone_hw[RUNTIME_RECORD_MILESTONES];   // connected, handshake completed, start time negotiated
    uint64_t cycles_all;                               // CPU cycles from startup to shutdown, idle included
    uint64_t cycles[THREAD_GROUPS];                    // CPU cycles per thread group from startup to shutdown
    uint32_t stack_used[THREAD_GROUPS];                // highest stack use per thread group (bytes)
    uint32_t coap[RUNTIME_RECORD_COAP];                // CoapUdpIpChannelTotalStats, in the order of the struct
    uint32_t net[RUNTIME_RECORD_NET];                  // ipv4 recv/drop, udp recv/drop, tcp recv/drop, processing_error
} RuntimeRecord;
_Static_assert(sizeof(RuntimeRecord) == 264, "RuntimeRecord must be 264 bytes (see metrics-collector)");
_Static_assert(RUNTIME_RECORD_EVENTS == RUNTIME_EVENT_COUNT, "update RuntimeRecord and the metrics-collector");

static RuntimeRecord runtime_record = {
    .milestone_hw = {NEVER, NEVER, NEVER},
};
static atomic_t runtime_events[RUNTIME_RECORD_EVENTS];
static uint64_t runtime_cycles_at_startup[THREAD_GROUPS];
static uint64_t runtime_cycles_all_at_startup;
static bool runtime_cycles_recorded = false;

// Overrides the weak hook of reactor-uc. Called from the runtime and from the network channels' threads, so it only
// counts (atomically) and reads the clock.
void lf_runtime_event_observed(Environment *env, RuntimeEvent event) {
    (void)env;
    if ((unsigned)event >= RUNTIME_RECORD_EVENTS) {
        return;
    }
    atomic_inc(&runtime_events[event]);
    if (event >= RUNTIME_EVENT_STARTUP_CONNECTED) {
        size_t i = event - RUNTIME_EVENT_STARTUP_CONNECTED;
        if (i < RUNTIME_RECORD_MILESTONES && runtime_record.milestone_hw[i] == NEVER) {
            runtime_record.milestone_hw[i] = PlatformZephyr_get_physical_time(NULL);
        }
    }
}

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

/** Called in record_startup: start of the CPU interval. */
static void runtime_record_startup(void) {
#if defined(RUNTIME_THREAD_STATS)
    runtime_read_cycles(runtime_cycles_at_startup, &runtime_cycles_all_at_startup);
#endif
}

/** Called in record_shutdown: CPU cycles from the startup reaction to the shutdown reaction. */
static void runtime_record_shutdown(void) {
#if defined(RUNTIME_THREAD_STATS)
    uint64_t cycles[THREAD_GROUPS];
    uint64_t cycles_all;
    runtime_read_cycles(cycles, &cycles_all);
    for (int i = 0; i < THREAD_GROUPS; i++) {
        runtime_record.cycles[i] = cycles[i] - runtime_cycles_at_startup[i];
    }
    runtime_record.cycles_all = cycles_all - runtime_cycles_all_at_startup;
    runtime_cycles_recorded = true;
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

/** Fill in the counters that are read at the end (events, stacks, CoAP, network) before the upload. */
static void runtime_record_finish(void) {
    runtime_record.version = RUNTIME_RECORD_VERSION;
    runtime_record.num_events = RUNTIME_RECORD_EVENTS;
    for (int i = 0; i < RUNTIME_RECORD_EVENTS; i++) {
        runtime_record.events[i] = (uint32_t)atomic_get(&runtime_events[i]);
    }
#if defined(RUNTIME_THREAD_STATS) && defined(CONFIG_THREAD_STACK_INFO) && defined(CONFIG_INIT_STACKS)
    memset(runtime_record.stack_used, 0, sizeof(runtime_record.stack_used));
    k_thread_foreach(runtime_add_thread_stack, runtime_record.stack_used);
#endif
#if defined(CONFIG_COAP)
    if (CoapUdpIpChannel_get_total_stats != NULL) {
        CoapUdpIpChannelTotalStats coap;
        _Static_assert(sizeof(coap) == RUNTIME_RECORD_COAP * sizeof(uint32_t), "update RuntimeRecord.coap");
        CoapUdpIpChannel_get_total_stats(&coap);
        memcpy(runtime_record.coap, &coap, sizeof(coap));
    }
#endif
#if defined(CONFIG_NET_STATISTICS_USER_API)
    struct net_stats st;
    if (net_mgmt(NET_REQUEST_STATS_GET_ALL, NULL, &st, sizeof(st)) == 0) {
        runtime_record.net[0] = st.ipv4.recv;
        runtime_record.net[1] = st.ipv4.drop;
        runtime_record.net[2] = st.udp.recv;
        runtime_record.net[3] = st.udp.drop;
#if defined(CONFIG_NET_STATISTICS_TCP)
        runtime_record.net[4] = st.tcp.recv;
        runtime_record.net[5] = st.tcp.drop;
#endif
        runtime_record.net[6] = st.processing_error;
    }
#endif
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

// The measurements are uploaded to the metrics-collector at COLLECTOR_IP after the benchmark: via TCP if TCP
// is enabled in the network stack (CONFIG_NET_TCP), otherwise via CoAP (CONFIG_COAP). This does not
// depend on the network channel used by the federates. Only one transport is used, so the measurements are
// never sent twice. Only the valid measurements are sent, as raw little-endian int64 values. The node id is
// the last byte of the source IP address. Without TCP and CoAP, the measurements are only printed to the log.
#define COLLECTOR_IP "192.168.0.1"

// Build id of the configuration (set by build_benchmark.sh via CMake, see build.json), uploaded first, so the
// metrics-collector can reject results of firmware from another build. 0: built without build_benchmark.sh.
#ifndef BENCHMARK_BUILD_ID
#define BENCHMARK_BUILD_ID 0u
#endif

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

static bool upload_measurements(const struct sockaddr *collector, size_t len) {
    upload_sock = zsock_socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (upload_sock < 0) {
        printf("Failed to create upload socket: %d\n", errno);
        return false;
    }

    char build_path[32];
    char path[32];
    char tardy_path[32];
    char clock_sync_path[32];
    snprintf(build_path, sizeof(build_path), "m/build/%u", (unsigned)BENCHMARK_BUILD_ID);
    snprintf(path, sizeof(path), "m/done/%u", (unsigned)measurement_index);
    snprintf(tardy_path, sizeof(tardy_path), "m/tardy/%u", (unsigned)tardy_count);
    snprintf(clock_sync_path, sizeof(clock_sync_path), "m/clocksync/%u", (unsigned)clock_sync_rounds);
    bool ok = send_chunk(collector, build_path, NULL, 0) && send_field(collector, 0, logical, len) &&
              send_field(collector, 1, physical, len) && send_field(collector, 2, latencies, len) &&
              send_field(collector, 3, tardiness, tardy_stored() * sizeof(interval_t)) &&
              send_chunk(collector, tardy_path, NULL, 0) &&
              send_field(collector, 4, clock_sync_records, clock_sync_stored() * sizeof(ClockSyncRecord)) &&
              send_chunk(collector, clock_sync_path, NULL, 0) &&
              (!startup_recorded || send_chunk(collector, "m/startup", (const uint8_t *)startup_record,
                                               sizeof(startup_record))) &&
              (!shutdown_recorded || send_chunk(collector, "m/shutdown", (const uint8_t *)shutdown_record,
                                                sizeof(shutdown_record))) &&
              send_chunk(collector, "m/runtime", (const uint8_t *)&runtime_record, sizeof(runtime_record)) &&
              send_chunk(collector, path, NULL, 0);
    zsock_close(upload_sock);
    return ok;
}

#elif defined(CONFIG_NET_TCP)
// One TCP connection: <build id: uint32> <count: uint32> <logical: count x int64> <physical: count x int64> <latency: count x int64>
// <tardy count: uint32> <stored: uint32> <tardiness: stored x int64>
// <clock-sync rounds: uint32> <stored: uint32> <records: stored x ClockSyncRecord>
// [<startup record: STARTUP_RECORD_LEN x int64>] (only if recorded)
// [<shutdown record: SHUTDOWN_RECORD_LEN x int64>] (only if recorded)
// <runtime record: 264 bytes> <its length: uint32> <RUNTIME_RECORD_MAGIC: uint32>
// The collector strips the runtime record (recognized by the magic number) first and then tells the optional records
// apart by the number of remaining bytes (32, 56 or 88).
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

    uint32_t build_id = sys_cpu_to_le32((uint32_t)BENCHMARK_BUILD_ID);
    uint32_t count = sys_cpu_to_le32((uint32_t)measurement_index);
    uint32_t tardy_total = sys_cpu_to_le32(tardy_count);
    uint32_t tardy_n = sys_cpu_to_le32((uint32_t)tardy_stored());
    uint32_t cs_total = sys_cpu_to_le32(clock_sync_rounds);
    uint32_t cs_n = sys_cpu_to_le32((uint32_t)clock_sync_stored());
    // The runtime record is appended last, followed by its length and a magic number, so that the collector can
    // tell it apart from the optional startup and shutdown records (and accepts uploads without it).
    const uint32_t runtime_footer[2] = {sys_cpu_to_le32((uint32_t)sizeof(runtime_record)),
                                        sys_cpu_to_le32(RUNTIME_RECORD_MAGIC)};
    bool ok = send_all(sock, &build_id, sizeof(build_id)) && send_all(sock, &count, sizeof(count)) &&
              send_all(sock, logical, len) &&
              send_all(sock, physical, len) && send_all(sock, latencies, len) &&
              send_all(sock, &tardy_total, sizeof(tardy_total)) && send_all(sock, &tardy_n, sizeof(tardy_n)) &&
              send_all(sock, tardiness, tardy_stored() * sizeof(interval_t)) &&
              send_all(sock, &cs_total, sizeof(cs_total)) && send_all(sock, &cs_n, sizeof(cs_n)) &&
              send_all(sock, clock_sync_records, clock_sync_stored() * sizeof(ClockSyncRecord)) &&
              (!startup_recorded || send_all(sock, startup_record, sizeof(startup_record))) &&
              (!shutdown_recorded || send_all(sock, shutdown_record, sizeof(shutdown_record))) &&
              send_all(sock, &runtime_record, sizeof(runtime_record)) &&
              send_all(sock, &runtime_footer, sizeof(runtime_footer));
    zsock_shutdown(sock, ZSOCK_SHUT_RDWR);
    zsock_close(sock);
    return ok;
}
#endif

void send_measurements() {
    clock_sync_records_in_order();
    runtime_record_finish();
    print_runtime_record();
#if defined(UPLOAD_TRANSPORT)
    struct sockaddr_in collector = {0};
    collector.sin_family = AF_INET;
    collector.sin_port = htons(COLLECTOR_PORT);
    zsock_inet_pton(AF_INET, COLLECTOR_IP, &collector.sin_addr);

    print_startup_record();
    print_shutdown_record();
    printf("Tardy inputs: %u (%u tardiness values stored)\n", (unsigned)tardy_count, (unsigned)tardy_stored());
    printf("Clock-sync rounds: %u (%u stored)\n", (unsigned)clock_sync_rounds, (unsigned)clock_sync_stored());
    printf("Uploading %u measurements (build id %u) to %s:%d via %s\n", (unsigned)measurement_index,
           (unsigned)BENCHMARK_BUILD_ID, COLLECTOR_IP, COLLECTOR_PORT, UPLOAD_TRANSPORT);
    const size_t len = measurement_index * sizeof(instant_t); // only the valid measurements
    if (upload_measurements((struct sockaddr *)&collector, len)) {
        printf("Uploaded measurements\n");
    } else {
        printf("Uploading measurements failed\n");
    }
#else
    printf("Neither TCP nor CoAP is enabled, printing the measurements instead of uploading them\n");
    print_startup_record();
    print_shutdown_record();
    print_measurements();
#endif
}
