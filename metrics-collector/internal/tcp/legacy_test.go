package tcp

import (
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"metrics-collector/internal/collector"
	"metrics-collector/internal/fixtures"
	"metrics-collector/internal/records"
)

var (
	u32    = fixtures.U32
	i64s   = fixtures.I64s
	encode = fixtures.Encode
	concat = fixtures.Concat
)

// tardyBlock encodes the tardy block <tardy count: uint32> <stored: uint32> <stored x int64>.
func tardyBlock(count uint32, tardiness ...int64) []byte {
	return concat(u32(count), u32(uint32(len(tardiness))), i64s(tardiness...))
}

// clockSyncBlock encodes the clock-sync block <rounds: uint32> <stored: uint32> <stored x record>.
func clockSyncBlock(rounds uint32, records ...records.ClockSyncRound) []byte {
	return concat(u32(rounds), u32(uint32(len(records))), encode(records))
}

// runtimeRecord is the runtime record with its footer.
func runtimeRecord() []byte {
	raw := encode(fixtures.Runtime())
	return concat(raw, u32(uint32(len(raw))), u32(RuntimeMagic))
}

// testUpload encodes an upload with build id 7 and one measurement (logical 100, physical 90, latency 5), followed by
// the given blocks and records.
func testUpload(rest ...[]byte) []byte {
	return concat(u32(7), u32(1), i64s(100, 90, 5), concat(rest...))
}

func TestServeLegacy(t *testing.T) {
	c := collector.New(filepath.Join(t.TempDir(), "run"), nil)
	l, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	go ServeLegacy(l, c)

	data := concat(u32(0), u32(3), i64s(100, 200, 300, 90, 210, 330, 5, 6, 7), // logical, physical, latency
		tardyBlock(0), clockSyncBlock(0), runtimeRecord())
	conn, err := net.Dial("tcp4", l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	conn.Write(data)
	conn.Close()

	for range 100 { // the server handles the connection asynchronously
		if c.Saved(1) {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	for file, want := range map[string]string{
		"1.csv":         "logical,physical,latency,lag\n100,90,5,-10\n200,210,6,10\n300,330,7,30\n",
		"1-runtime.csv": fixtures.RuntimeCSV,
	} {
		if got, err := os.ReadFile(filepath.Join(c.Dir(), file)); err != nil || string(got) != want {
			t.Errorf("%s: got %q (%v), want %q", file, got, err, want)
		}
	}
}

// The optional records at the end of an upload are told apart by their size (startup, shutdown) or the footer
// (runtime).
func TestParseRecords(t *testing.T) {
	startup, shutdown := encode(fixtures.Startup), encode(fixtures.Shutdown)
	for _, tc := range []struct {
		name                                   string
		trailer                                []byte
		wantStartup, wantShutdown, wantRuntime bool
	}{
		{"none", nil, false, false, false},
		{"startup", startup, true, false, false},
		{"shutdown", shutdown, false, true, false},
		{"both", concat(startup, shutdown), true, true, false},
		{"runtime", runtimeRecord(), false, false, true},
		{"all", concat(startup, shutdown, runtimeRecord()), true, true, true},
	} {
		buildID, r, err := Parse(testUpload(tardyBlock(0), clockSyncBlock(0), tc.trailer))
		if err != nil || buildID != 7 || len(r.Measurements.Logical) != 1 {
			t.Errorf("%s: build %d, results %+v, err %v", tc.name, buildID, r, err)
			continue
		}
		if (r.Startup != nil) != tc.wantStartup || (r.Startup != nil && *r.Startup != fixtures.Startup) {
			t.Errorf("%s: startup record %+v", tc.name, r.Startup)
		}
		if (r.Shutdown != nil) != tc.wantShutdown || (r.Shutdown != nil && *r.Shutdown != fixtures.Shutdown) {
			t.Errorf("%s: shutdown record %+v", tc.name, r.Shutdown)
		}
		if (r.Runtime != nil) != tc.wantRuntime || (r.Runtime != nil && *r.Runtime != fixtures.Runtime()) {
			t.Errorf("%s: runtime record %+v", tc.name, r.Runtime)
		}
	}
}

func TestParseCounted(t *testing.T) {
	// 7 tardy inputs, but only 4 values stored: exactly as large as a startup record, which must not be confused
	_, r, err := Parse(testUpload(tardyBlock(7, 10, 20, 30, 40), clockSyncBlock(5, fixtures.ClockSyncRounds...)))
	if err != nil {
		t.Fatal(err)
	}
	if r.Startup != nil || r.Tardy.Total != 7 || len(r.Tardy.Stored) != 4 || r.Tardy.Stored[3] != 40 {
		t.Fatalf("got tardy %+v, startup %v", r.Tardy, r.Startup)
	}
	if r.ClockSync.Total != 5 || len(r.ClockSync.Stored) != 3 || r.ClockSync.Stored[2] != fixtures.ClockSyncRounds[2] {
		t.Fatalf("got clock sync %+v", r.ClockSync)
	}
}

func TestParseInvalid(t *testing.T) {
	for _, tc := range []struct {
		name string
		data []byte
	}{
		{"truncated measurements", concat(u32(0), u32(2), i64s(1, 2, 3))},
		{"no tardy block", testUpload()},
		{"more tardiness values than tardy inputs", testUpload(tardyBlock(1, 10, 20), clockSyncBlock(0))},
		{"no clock-sync block", testUpload(tardyBlock(0))},
		{"more clock-sync records than rounds",
			testUpload(tardyBlock(0), clockSyncBlock(1, fixtures.ClockSyncRounds[:2]...))},
		{"unknown trailer", testUpload(tardyBlock(0), clockSyncBlock(0), make([]byte, 40))},
	} {
		if _, _, err := Parse(tc.data); err == nil {
			t.Errorf("%s: accepted", tc.name)
		}
	}
}

func TestSplitRuntimeRecord(t *testing.T) {
	data := testUpload(tardyBlock(0), clockSyncBlock(0))
	if rest, raw := splitRuntimeRecord(data); raw != nil || len(rest) != len(data) {
		t.Fatalf("upload without runtime record: got record of %d bytes", len(raw))
	}
	rest, raw := splitRuntimeRecord(concat(data, runtimeRecord()))
	if len(rest) != len(data) || len(raw) != 264 {
		t.Fatalf("got %d bytes of upload and %d of runtime record", len(rest), len(raw))
	}
}
