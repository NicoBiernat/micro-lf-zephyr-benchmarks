package records_test

import (
	"encoding/binary"
	"os"
	"path/filepath"
	"testing"

	"metrics-collector/internal/fixtures"
	"metrics-collector/internal/records"
)

// The records must have the sizes of the firmware's structs.
func TestRecordSizes(t *testing.T) {
	for _, tc := range []struct {
		name   string
		record any
		size   int
	}{
		{"ClockSyncRecord", records.ClockSyncRound{}, 40},
		{"startup record", records.Startup{}, 32},
		{"shutdown record", records.Shutdown{}, 56},
		{"RuntimeRecord", records.Runtime{}, 264},
	} {
		if got := binary.Size(tc.record); got != tc.size {
			t.Errorf("%s: %d bytes, the firmware sends %d", tc.name, got, tc.size)
		}
	}
}

// Every record round-trips through its encoding and is written as the expected CSV file.
func TestSave(t *testing.T) {
	startup, err := records.DecodeRecord[records.Startup](fixtures.Encode(fixtures.Startup), "startup")
	if err != nil {
		t.Fatal(err)
	}
	shutdown, err := records.DecodeRecord[records.Shutdown](fixtures.Encode(fixtures.Shutdown), "shutdown")
	if err != nil {
		t.Fatal(err)
	}
	runtime, err := records.DecodeRuntime(fixtures.Encode(fixtures.Runtime()))
	if err != nil {
		t.Fatal(err)
	}
	clockSync, err := records.DecodeCounted[records.ClockSyncRound](5, fixtures.Encode(fixtures.ClockSyncRounds),
		"clock-sync records", "rounds")
	if err != nil {
		t.Fatal(err)
	}
	measurements, err := records.DecodeMeasurements(fixtures.I64s(100, 200), fixtures.I64s(90, 210),
		fixtures.I64s(5, 6), 2)
	if err != nil {
		t.Fatal(err)
	}
	r := &records.Results{Measurements: measurements, Tardy: &records.Counted[int64]{Total: 3, Stored: []int64{10}},
		ClockSync: clockSync, Startup: startup, Shutdown: shutdown, Runtime: runtime}

	dir := t.TempDir()
	for range 2 { // <id>.csv is appended to, the other files are replaced
		if err := r.Save(dir, 4); err != nil {
			t.Fatal(err)
		}
	}
	const measurementsCSV = "logical,physical,latency,lag\n100,90,5,-10\n200,210,6,10\n"
	for file, want := range map[string]string{
		"4.csv":           measurementsCSV + measurementsCSV,
		"4-tardy.csv":     "tardy_count,tardiness\n3,10\n",
		"4-clocksync.csv": fixtures.ClockSyncCSV,
		"4-startup.csv":   fixtures.StartupCSV,
		"4-shutdown.csv":  fixtures.ShutdownCSV,
		"4-runtime.csv":   fixtures.RuntimeCSV,
	} {
		if got, err := os.ReadFile(filepath.Join(dir, file)); err != nil || string(got) != want {
			t.Errorf("%s: got %q (%v), want %q", file, got, err, want)
		}
	}
}

// Without stored values, the counted files have one row with the total and empty cells.
func TestCountedTablesEmpty(t *testing.T) {
	if got := records.TardyTable(&records.Counted[int64]{}).Rows; len(got) != 1 || got[0][0] != "0" || got[0][1] != "" {
		t.Errorf("tardy: got %q", got)
	}
	got := records.ClockSyncTable(&records.Counted[records.ClockSyncRound]{}).Rows
	if len(got) != 1 || len(got[0]) != 11 || got[0][0] != "0" || got[0][10] != "" {
		t.Errorf("clock sync: got %q", got)
	}
}

func TestShutdownNotRequested(t *testing.T) {
	s := records.Shutdown{ShutdownHW: 1, ShutdownPhysical: 1_000_000_300, ShutdownTime: 1_000_000_000,
		RequestPhysical: fixtures.Never, RequestTime: fixtures.Never, RequestMicrostep: fixtures.Never}
	if got := s.Table().Rows[0]; len(got) != 9 || got[4] != "" || got[5] != "" || got[6] != "" || got[7] != "300" ||
		got[8] != "" {
		t.Fatalf("got row %q, want empty request columns", got)
	}
}

func TestDecodeErrors(t *testing.T) {
	other := fixtures.Runtime()
	other.Version = 2
	versionTwo := fixtures.Encode(other)
	other = fixtures.Runtime()
	other.NumEvents = 13
	moreEvents := fixtures.Encode(other)
	for name, decode := range map[string]func() error{
		"runtime version 2":  func() error { _, err := records.DecodeRuntime(versionTwo); return err },
		"13 runtime events":  func() error { _, err := records.DecodeRuntime(moreEvents); return err },
		"short runtime":      func() error { _, err := records.DecodeRuntime(make([]byte, 10)); return err },
		"short startup":      func() error { _, err := records.DecodeRecord[records.Startup]([]byte{1}, "s"); return err },
		"values, no total":   func() error { _, err := records.DecodeCounted[int64](-1, make([]byte, 8), "v", "u"); return err },
		"more than total":    func() error { _, err := records.DecodeCounted[int64](1, make([]byte, 16), "v", "u"); return err },
		"partial value":      func() error { _, err := records.DecodeCounted[int64](1, make([]byte, 7), "v", "u"); return err },
		"short measurements": func() error { _, err := records.DecodeMeasurements(nil, nil, nil, 1); return err },
	} {
		if decode() == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	if r, err := records.DecodeRuntime(nil); r != nil || err != nil {
		t.Errorf("no runtime record: got %v, %v", r, err)
	}
	if c, err := records.DecodeCounted[int64](-1, nil, "v", "u"); c != nil || err != nil {
		t.Errorf("no counted values: got %v, %v", c, err)
	}
}
