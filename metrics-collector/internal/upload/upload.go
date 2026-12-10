// Package upload decodes the upload of a node: one lfbench.Upload message (proto/benchmark.proto of the template,
// generated into package pb). Both transports deliver it as bytes (see packages coap and tcp); the decoding does not
// depend on the transport.
package upload

import (
	"errors"
	"fmt"
	"math"

	"google.golang.org/protobuf/proto"

	"metrics-collector/internal/pb"
	"metrics-collector/internal/records"
)

// Decode decodes an upload into the build id of the firmware and the results.
func Decode(data []byte) (uint32, *records.Results, error) {
	var u pb.Upload
	if err := proto.Unmarshal(data, &u); err != nil {
		return 0, nil, fmt.Errorf("decoding the upload: %w", err)
	}
	r := &records.Results{}
	var errs [4]error
	r.Measurements, errs[0] = measurements(&u)
	r.Tardy, errs[1] = counted(u.GetTardyTotal(), u.GetTardiness(), "tardiness values", "tardy inputs")
	r.ClockSync, errs[2] = clockSync(&u)
	r.Startup = startup(u.GetStartup())
	r.Shutdown = shutdown(u.GetShutdown())
	r.Runtime, errs[3] = runtime(u.GetRuntime())
	if err := errors.Join(errs[:]...); err != nil {
		return 0, nil, err
	}
	return u.GetBuildId(), r, nil
}

func measurements(u *pb.Upload) (*records.Measurements, error) {
	m := &records.Measurements{Logical: u.GetLogical(), Physical: u.GetPhysical(), Latency: u.GetLatency(),
		Tardy: u.GetTardy()}
	if len(m.Physical) != len(m.Logical) || len(m.Latency) != len(m.Logical) {
		return nil, fmt.Errorf("%d logical times, %d physical times and %d latencies, expected the same number",
			len(m.Logical), len(m.Physical), len(m.Latency))
	}
	if m.Tardy != nil && len(m.Tardy) != len(m.Logical) {
		return nil, fmt.Errorf("%d tardy flags for %d measurements", len(m.Tardy), len(m.Logical))
	}
	if m.Logical == nil { // an upload without measurements still writes <id>.csv with the header
		m.Logical, m.Physical, m.Latency = []int64{}, []int64{}, []int64{}
	}
	return m, nil
}

func counted[T any](total uint32, stored []T, what, unit string) (*records.Counted[T], error) {
	if len(stored) > int(total) {
		return nil, fmt.Errorf("received %d %s but only %d %s", len(stored), what, total, unit)
	}
	return &records.Counted[T]{Total: int64(total), Stored: stored}, nil
}

func clockSync(u *pb.Upload) (*records.Counted[records.ClockSyncRound], error) {
	rounds := make([]records.ClockSyncRound, 0, len(u.GetClockSync()))
	for _, r := range u.GetClockSync() {
		if r.GetResult() > math.MaxUint8 || r.GetPriority() > math.MaxUint8 || r.GetMasterIndex() > math.MaxInt16 ||
			r.GetMasterIndex() < math.MinInt16 {
			return nil, fmt.Errorf("clock-sync round %d out of range: %v", r.GetSequenceNumber(), r)
		}
		rounds = append(rounds, records.ClockSyncRound{HWTime: r.GetHwTime(), SyncedTime: r.GetSyncedTime(),
			Offset: r.GetOffset(), RTT: r.GetRtt(), Correction: r.GetCorrection(), Seq: r.GetSequenceNumber(),
			Result: uint8(r.GetResult()), Priority: uint8(r.GetPriority()), MasterIndex: int16(r.GetMasterIndex())})
	}
	return counted(u.GetClockSyncTotal(), rounds, "clock-sync records", "rounds")
}

func startup(s *pb.Startup) *records.Startup {
	if s == nil {
		return nil
	}
	return &records.Startup{BootHW: s.GetBootHw(), StartupHW: s.GetStartupHw(), StartupPhysical: s.GetStartupPhysical(),
		StartTime: s.GetStartTime()}
}

// shutdown converts the shutdown record; without a request, the request fields are NEVER (math.MinInt64).
func shutdown(s *pb.Shutdown) *records.Shutdown {
	if s == nil {
		return nil
	}
	r := &records.Shutdown{ShutdownHW: s.GetShutdownHw(), ShutdownPhysical: s.GetShutdownPhysical(),
		ShutdownTime: s.GetShutdownTime(), ShutdownMicrostep: int64(s.GetShutdownMicrostep()),
		RequestPhysical: math.MinInt64, RequestTime: math.MinInt64, RequestMicrostep: math.MinInt64}
	if req := s.GetRequest(); req != nil {
		r.RequestPhysical, r.RequestTime, r.RequestMicrostep = req.GetPhysical(), req.GetTime(),
			int64(req.GetMicrostep())
	}
	return r
}

// fill copies values into the array dst. Fewer values leave the rest 0 (e.g. counters that a platform does not
// have), more values are an error (firmware that knows more entries than this collector).
func fill[T any](dst []T, values []T, what string) error {
	if len(values) > len(dst) {
		return fmt.Errorf("runtime record: %d %s, expected at most %d", len(values), what, len(dst))
	}
	copy(dst, values)
	return nil
}

func runtime(rt *pb.Runtime) (*records.Runtime, error) {
	if rt == nil {
		return nil, nil
	}
	r := &records.Runtime{CyclesAll: rt.GetCyclesAll()}
	r.Milestones = [len(r.Milestones)]int64{math.MinInt64, math.MinInt64, math.MinInt64}
	err := errors.Join(fill(r.Events[:], rt.GetEvents(), "events"),
		fill(r.Milestones[:], rt.GetMilestones(), "milestones"), fill(r.Cycles[:], rt.GetCycles(), "cycle counts"),
		fill(r.StackUsed[:], rt.GetStackUsed(), "stack sizes"), fill(r.Coap[:], rt.GetCoap(), "CoAP counters"),
		fill(r.Net[:], rt.GetNet(), "network counters"))
	if err != nil {
		return nil, err
	}
	return r, nil
}
