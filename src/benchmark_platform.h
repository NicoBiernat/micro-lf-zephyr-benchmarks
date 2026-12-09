#ifndef BENCHMARK_PLATFORM_H
#define BENCHMARK_PLATFORM_H

// Internal interface between the platform-independent part of the benchmark support (benchmark.c: measurements,
// startup/shutdown/tardy/clock-sync records, runtime record) and its platform part (benchmark_zephyr.c,
// benchmark_posix.c: clock, CPU statistics, upload). Not for LF programs, they only include benchmark.h.

#include <stddef.h>
#include <stdint.h>
#include "benchmark.h"

// One clock-sync round, as recorded (encoded as lfbench.ClockSyncRound, see proto/benchmark.proto).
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

// Runtime summary, see benchmark.c (encoded as lfbench.Runtime). The array sizes are the max_count of
// proto/benchmark.options.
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
    uint32_t events[RUNTIME_RECORD_EVENTS];            // count per RuntimeEvent
    int64_t milestone_hw[RUNTIME_RECORD_MILESTONES];   // connected, handshake completed, start time negotiated
    uint64_t cycles_all;                               // CPU cycles from startup to shutdown, idle included
    uint64_t cycles[THREAD_GROUPS];                    // CPU cycles per thread group from startup to shutdown
    uint32_t stack_used[THREAD_GROUPS];                // highest stack use per thread group (bytes)
    uint32_t coap[RUNTIME_RECORD_COAP];                // CoapUdpIpChannelTotalStats, in the order of the struct
    uint32_t net[RUNTIME_RECORD_NET];                  // ipv4 recv/drop, udp recv/drop, tcp recv/drop, processing_error
} RuntimeRecord;

#define STARTUP_RECORD_LEN 4
#define SHUTDOWN_RECORD_LEN 7

// ---- the upload: an encoded byte stream ----
// benchmark.c encodes everything that is uploaded after the run as one lfbench.Upload message
// (proto/benchmark.proto). The transports of the platform part only move these bytes to the metrics-collector and
// report whether it accepted them; they know nothing about the encoding.

/** Receives the next `len` bytes of the payload. Returns false to abort (e.g. the connection failed). */
typedef bool (*BenchmarkWriteFn)(void *ctx, const uint8_t *data, size_t len);

/** The encoded upload. It is not stored in RAM, but produced on demand (from the measurement arrays) as often as a
 * transport needs it: benchmark_payload_write calls `write` with consecutive parts of all `size` bytes, in chunks of
 * at most BENCHMARK_PAYLOAD_CHUNK bytes. It produces the same bytes every time. */
typedef struct {
    size_t size;
    bool (*produce)(const void *source, BenchmarkWriteFn write, void *ctx);
    const void *source;
} BenchmarkPayload;
#define BENCHMARK_PAYLOAD_CHUNK 128

static inline bool benchmark_payload_write(const BenchmarkPayload *payload, BenchmarkWriteFn write, void *ctx) {
    return payload->produce(payload->source, write, ctx);
}

/** Writes `value` as a protobuf varint (LEB128) to `out`, returns the number of bytes (at most 10). For the length
 * prefix of stream transports (TCP), which delimit the payload themselves. */
size_t benchmark_varint(uint64_t value, uint8_t out[10]);

typedef enum {
    BENCHMARK_UPLOAD_OK,           // the collector accepted the upload
    BENCHMARK_UPLOAD_FAILED,       // the transfer failed (worth another attempt)
    BENCHMARK_UPLOAD_REJECTED,     // the collector rejected the upload (e.g. firmware of another build): final
    BENCHMARK_UPLOAD_NO_TRANSPORT, // the platform has no upload transport (the measurements are printed instead)
} BenchmarkUploadResult;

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

/** Transfers the payload to the metrics-collector once (benchmark.c retries failed attempts). Prints which
 * transport it uses. */
BenchmarkUploadResult benchmark_platform_upload(const BenchmarkPayload *payload);

#endif
