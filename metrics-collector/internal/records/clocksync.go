package records

import "strconv"

// ClockSyncRound is one clock-sync round of a federate as recorded by lf_clock_sync_round_observed in benchmark.c
// (lfbench.ClockSyncRound; 40 bytes in the legacy upload). Times are in nanoseconds, the correction in ppb. A
// federate stores a limited number of rounds: the first and the most recent ones if it ran more (gaps are visible in
// the sequence numbers).
type ClockSyncRound struct {
	HWTime      int64 // raw platform time at the end of the round (monotonic, never stepped)
	SyncedTime  int64 // synchronized physical time at the end of the round (after the correction)
	Offset      int64 // measured offset to the master before the correction (0 if discarded)
	RTT         int32 // round-trip time (negative if discarded)
	Correction  int32 // servo output in ppb (0 unless adjusted)
	Seq         uint32
	Result      uint8 // ClockSyncRoundResult of reactor-uc, see clockSyncResultNames
	Priority    uint8 // hops to the grandmaster, 255 if unknown
	MasterIndex int16 // neighbor index of the master
}

// clockSyncResultNames maps ClockSyncRoundResult of reactor-uc to names.
var clockSyncResultNames = []string{"adjusted", "stepped", "step_failed", "discarded"}

const clockSyncDiscarded = 3

func (r ClockSyncRound) resultName() string {
	if int(r.Result) < len(clockSyncResultNames) {
		return clockSyncResultNames[r.Result]
	}
	return strconv.Itoa(int(r.Result))
}

// errorBound is an upper bound of the clock error to the master at the time of the measurement: the measured
// offset plus half the RTT, which bounds the error caused by an asymmetric path. -1 for discarded rounds.
func (r ClockSyncRound) errorBound() int64 {
	if r.RTT < 0 || r.Result == clockSyncDiscarded {
		return -1
	}
	return max(r.Offset, -r.Offset) + int64(r.RTT)/2
}

// ClockSyncTable is <id>-clocksync.csv: one row per stored round with the total number of rounds in every row (a
// single row with empty round columns if no round is stored, e.g. on the grandmaster). Rounds are correlated with
// the measurements via synced_time, which is on the same axis as the physical times of the measurements.
// synced_time - hw_time is the cumulative correction of the clock.
func ClockSyncTable(cs *Counted[ClockSyncRound]) Table {
	header := []string{"rounds_total", "seq", "result", "priority", "master_index", "hw_time", "synced_time",
		"offset", "rtt", "correction_ppb", "error_bound"}
	return countedTable(cs, "clocksync", header, func(r ClockSyncRound) []string {
		return []string{utoa(r.Seq), r.resultName(), utoa(r.Priority), itoa(r.MasterIndex), itoa(r.HWTime),
			itoa(r.SyncedTime), itoa(r.Offset), itoa(r.RTT), itoa(r.Correction), itoa(r.errorBound())}
	})
}
