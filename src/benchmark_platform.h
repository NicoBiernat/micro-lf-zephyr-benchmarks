#ifndef BENCHMARK_PLATFORM_H
#define BENCHMARK_PLATFORM_H

// Internal interface between the platform-independent part of the benchmark support (benchmark.c: measurements,
// startup/shutdown/tardy/clock-sync records, runtime record) and its platform part (benchmark_zephyr.c,
// benchmark_posix.c: clock, CPU statistics, upload). Not for LF programs, they only include benchmark.h.

#include <stddef.h>
#include <stdint.h>
#include "benchmark.h"

// One clock-sync round, little-endian (40 bytes), must match clockSyncRecordBytes in metrics-collector/main.go.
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

// Runtime summary, see benchmark.c. Layout must match the metrics-collector (runtime.go).
#define RUNTIME_RECORD_VERSION 1
#define RUNTIME_RECORD_MAGIC 0x31544e52u // "RNT1" little-endian, ends the TCP upload if the runtime record is sent
#define RUNTIME_RECORD_EVENTS 12
#define RUNTIME_RECORD_MILESTONES 3
#define RUNTIME_RECORD_COAP 10
#define RUNTIME_RECORD_NET 7

// Thread groups (Zephyr, by thread name, see benchmark_zephyr.c). The metrics-collector names the columns in this
// order. On POSIX, all of them stay 0 (not available).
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

#define STARTUP_RECORD_LEN 4
#define SHUTDOWN_RECORD_LEN 7

// Everything that is uploaded after the run, as data. Each transport serializes it in its own format (CoAP: one
// resource per field, see benchmark_zephyr.c; TCP: benchmark_tcp_segments).
typedef struct {
    uint32_t build_id;               // BENCHMARK_BUILD_ID
    uint32_t count;                  // valid measurements
    const instant_t *logical;        // count values each
    const instant_t *physical;
    const interval_t *latencies;
    uint32_t tardy_total;            // all tardy inputs
    uint32_t tardy_stored;           // stored tardiness values (at most N_TARDY)
    const interval_t *tardiness;
    uint32_t clock_sync_total;       // all clock-sync rounds
    uint32_t clock_sync_stored;      // stored records (at most N_CLOCK_SYNC), in chronological order
    const ClockSyncRecord *clock_sync;
    const instant_t *startup;        // STARTUP_RECORD_LEN values, NULL if not recorded
    const instant_t *shutdown;       // SHUTDOWN_RECORD_LEN values, NULL if not recorded
    const RuntimeRecord *runtime;
} BenchmarkUpload;

// The TCP upload as a list of byte ranges, in this order (the metrics-collector parses it):
//   <build id: uint32> <count: uint32> <logical: count x int64> <physical: count x int64> <latency: count x int64>
//   <tardy count: uint32> <stored: uint32> <tardiness: stored x int64>
//   <clock-sync rounds: uint32> <stored: uint32> <records: stored x ClockSyncRecord>
//   [<startup record: STARTUP_RECORD_LEN x int64>] (only if recorded)
//   [<shutdown record: SHUTDOWN_RECORD_LEN x int64>] (only if recorded)
//   <runtime record: 264 bytes> <its length: uint32> <RUNTIME_RECORD_MAGIC: uint32>
// The collector strips the runtime record (recognized by the magic number) first and then tells the optional records
// apart by the number of remaining bytes (32, 56 or 88). All values are little-endian (both platforms are).
typedef struct {
    const void *data;
    size_t len;
} BenchmarkSegment;
#define BENCHMARK_TCP_SEGMENTS 16

/** Fills `seg` with the TCP upload of `upload` and returns the number of segments (at most BENCHMARK_TCP_SEGMENTS).
 * The header words live in `upload`-independent static storage until the next call. */
size_t benchmark_tcp_segments(const BenchmarkUpload *upload, BenchmarkSegment seg[BENCHMARK_TCP_SEGMENTS]);

// ---- provided by the platform part ----

/** Raw (not clock-synchronized) platform clock; callable before the runtime is initialized. */
instant_t benchmark_raw_time(void);

/** Counts a RuntimeEvent (atomically: also called from the network channels' threads). */
void benchmark_event_inc(unsigned event);
uint32_t benchmark_event_get(unsigned event);

/** CPU statistics: called in the startup reaction, in the shutdown reaction (returns true if record->cycles were
 * filled), and before the upload (stacks, CoAP and network counters). */
void benchmark_platform_runtime_startup(void);
bool benchmark_platform_runtime_shutdown(RuntimeRecord *record);
void benchmark_platform_runtime_finish(RuntimeRecord *record);

/** Uploads to the metrics-collector. Returns false if it failed or if the platform has no upload transport
 * (*attempted is then false, and the caller prints the measurements instead). */
bool benchmark_platform_upload(const BenchmarkUpload *upload, bool *attempted);

#endif
