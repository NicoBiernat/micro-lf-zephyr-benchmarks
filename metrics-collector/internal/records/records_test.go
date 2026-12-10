package records_test

import (
	"os"
	"path/filepath"
	"testing"

	"metrics-collector/internal/fixtures"
	"metrics-collector/internal/records"
)

// Every record is written as the expected CSV file.
func TestSave(t *testing.T) {
	startup, shutdown, runtime := fixtures.Startup, fixtures.Shutdown, fixtures.Runtime()
	clockSync := &records.Counted[records.ClockSyncRound]{Total: 5, Stored: fixtures.ClockSyncRounds}
	measurements := &records.Measurements{Logical: []int64{100, 200}, Physical: []int64{90, 210}, Latency: []int64{5, 6}}
	r := &records.Results{Measurements: measurements, Tardy: &records.Counted[int64]{Total: 3, Stored: []int64{10}},
		ClockSync: clockSync, Startup: &startup, Shutdown: &shutdown, Runtime: &runtime}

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

// With tardy flags, <id>.csv has the column tardy (0/1).
func TestMeasurementsTardyColumn(t *testing.T) {
	m := &records.Measurements{Logical: []int64{100, 200}, Physical: []int64{90, 210}, Latency: []int64{5, 6},
		Tardy: []bool{false, true}}
	tab := m.Table()
	if len(tab.Header) != 5 || tab.Header[4] != "tardy" || tab.Rows[0][4] != "0" || tab.Rows[1][4] != "1" {
		t.Fatalf("got %q %q", tab.Header, tab.Rows)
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
