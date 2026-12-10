package upload

import (
	"math"
	"os"
	"strings"
	"testing"

	"metrics-collector/internal/fixtures"
	"metrics-collector/internal/pb"
	"metrics-collector/internal/records"
)

func TestDecode(t *testing.T) {
	buildID, r, err := Decode(fixtures.Marshal(fixtures.Upload(42, [3]int64{100, 90, 5}, [3]int64{200, 210, 6})))
	if err != nil {
		t.Fatal(err)
	}
	if buildID != 42 || len(r.Measurements.Logical) != 2 || r.Measurements.Physical[1] != 210 ||
		r.Measurements.Latency[0] != 5 {
		t.Fatalf("build %d, measurements %+v", buildID, r.Measurements)
	}
	if *r.Startup != fixtures.Startup || *r.Shutdown != fixtures.Shutdown || *r.Runtime != fixtures.Runtime() {
		t.Fatalf("records %+v %+v %+v", r.Startup, r.Shutdown, r.Runtime)
	}
	if r.ClockSync.Total != 5 || len(r.ClockSync.Stored) != 3 || r.ClockSync.Stored[2] != fixtures.ClockSyncRounds[2] {
		t.Fatalf("clock sync %+v", r.ClockSync)
	}
	if r.Tardy.Total != 0 || len(r.Tardy.Stored) != 0 {
		t.Fatalf("tardy %+v", r.Tardy)
	}
	// The CSV files of the records.
	for _, tab := range r.Tables() {
		if tab.Suffix == "runtime" && csv(tab) != fixtures.RuntimeCSV || tab.Suffix == "clocksync" &&
			csv(tab) != fixtures.ClockSyncCSV || tab.Suffix == "shutdown" && csv(tab) != fixtures.ShutdownCSV {
			t.Errorf("%s: %q", tab.Suffix, csv(tab))
		}
	}
}

func csv(t records.Table) string {
	s := strings.Join(t.Header, ",") + "\n"
	for _, row := range t.Rows {
		s += strings.Join(row, ",") + "\n"
	}
	return s
}

// Records that the federate did not record are absent; a shutdown without request has NEVER as request.
func TestDecodeOptional(t *testing.T) {
	u := &pb.Upload{Shutdown: &pb.Shutdown{ShutdownTime: 7}}
	_, r, err := Decode(fixtures.Marshal(u))
	if err != nil {
		t.Fatal(err)
	}
	if r.Startup != nil || r.Runtime != nil || r.Measurements == nil || len(r.Measurements.Logical) != 0 {
		t.Fatalf("got %+v", r)
	}
	if r.Shutdown.RequestTime != math.MinInt64 || r.Shutdown.RequestPhysical != math.MinInt64 {
		t.Fatalf("shutdown %+v", r.Shutdown)
	}
	// A platform without CPU statistics sends fewer entries: the rest stays 0.
	u = &pb.Upload{Runtime: &pb.Runtime{Events: []uint32{1, 2}}}
	if _, r, err = Decode(fixtures.Marshal(u)); err != nil || r.Runtime.Events[1] != 2 || r.Runtime.Events[2] != 0 ||
		r.Runtime.Milestones[0] != math.MinInt64 {
		t.Fatalf("runtime %+v, %v", r.Runtime, err)
	}
}

func TestDecodeInvalid(t *testing.T) {
	for _, tc := range []struct {
		name string
		data []byte
	}{
		{"not protobuf", []byte{0xff, 0xff, 0xff}},
		{"truncated", fixtures.Marshal(fixtures.Upload(1, [3]int64{1, 2, 3}))[:20]},
		{"fewer physical times", fixtures.Marshal(&pb.Upload{Logical: []int64{1, 2}, Physical: []int64{1},
			Latency: []int64{1, 2}})},
		{"fewer tardy flags than measurements", fixtures.Marshal(&pb.Upload{Logical: []int64{1, 2},
			Physical: []int64{1, 2}, Latency: []int64{1, 2}, Tardy: []bool{true}})},
		{"more tardiness values than tardy inputs", fixtures.Marshal(&pb.Upload{TardyTotal: 1,
			Tardiness: []int64{1, 2}})},
		{"more clock-sync records than rounds", fixtures.Marshal(&pb.Upload{ClockSync: []*pb.ClockSyncRound{{}}})},
		{"too many events", fixtures.Marshal(&pb.Upload{Runtime: &pb.Runtime{Events: make([]uint32, 13)}})},
	} {
		if _, _, err := Decode(tc.data); err == nil {
			t.Errorf("%s: accepted", tc.name)
		}
	}
}

// firmware.bin is encoded by the firmware's encoder (testdata/encoder.c with 3 measurements): the C and the Go side
// agree on the encoding.
func TestFirmwareEncoding(t *testing.T) {
	data, err := os.ReadFile("testdata/firmware.bin")
	if err != nil {
		t.Fatal(err)
	}
	buildID, r, err := Decode(data)
	if err != nil {
		t.Fatal(err)
	}
	m := r.Measurements
	if buildID != 0 || len(m.Logical) != 3 || m.Logical[2] != 1_000_100_000_000 || m.Physical[2] != 1_000_100_123_458 ||
		m.Latency[2] != 23_458 || len(m.Tardy) != 3 || m.Tardy[0] || !m.Tardy[1] || m.Tardy[2] {
		t.Fatalf("build %d, measurements %+v", buildID, m)
	}
	if r.Tardy.Total != 5 || len(r.Tardy.Stored) != 5 || r.Tardy.Stored[4] != 4 {
		t.Fatalf("tardy %+v", r.Tardy)
	}
	// 200 rounds, 128 stored: the first 16 and the last 112 (in order), so round 16 is followed by round 88.
	cs := r.ClockSync
	if cs.Total != 200 || len(cs.Stored) != 128 || cs.Stored[15].Seq != 15 || cs.Stored[16].Seq != 88 ||
		cs.Stored[127].Seq != 199 || cs.Stored[1].Result != 1 || cs.Stored[1].Offset != -29_999 ||
		cs.Stored[1].RTT != 200_001 || cs.Stored[1].MasterIndex != -1 || cs.Stored[1].Correction != -1500 {
		t.Fatalf("clock sync: %d of %d, %+v %+v", len(cs.Stored), cs.Total, cs.Stored[1], cs.Stored[16])
	}
	want := records.Startup{BootHW: 2_000_000_000, StartupHW: 12_000_000_000, StartupPhysical: 1_000_000_500_000,
		StartTime: 1_000_000_000_000}
	if *r.Startup != want {
		t.Fatalf("startup %+v", r.Startup)
	}
	if s := r.Shutdown; s.ShutdownTime != 1_060_000_000_000 || s.ShutdownMicrostep != 1 ||
		s.RequestTime != 1_059_900_000_000 || s.RequestMicrostep != 0 || s.RequestPhysical != 1_059_900_100_000 {
		t.Fatalf("shutdown %+v", s)
	}
	rt := r.Runtime
	if rt.Events[9] != 1 || rt.Milestones[0] != 2_000_000_000 || rt.Milestones[1] != math.MinInt64 ||
		rt.CyclesAll != 900 || rt.Cycles[8] != 80 || rt.StackUsed[1] != 100 || rt.Coap[9] != 29 || rt.Net[6] != 36 {
		t.Fatalf("runtime %+v", rt)
	}
}
