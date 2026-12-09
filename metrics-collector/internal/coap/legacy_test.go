package coap

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/plgd-dev/go-coap/v3/message"
	"github.com/plgd-dev/go-coap/v3/message/codes"
	coapNet "github.com/plgd-dev/go-coap/v3/net"
	"github.com/plgd-dev/go-coap/v3/net/blockwise"
	"github.com/plgd-dev/go-coap/v3/options"
	"github.com/plgd-dev/go-coap/v3/udp"
	"github.com/plgd-dev/go-coap/v3/udp/client"

	"metrics-collector/internal/collector"
	"metrics-collector/internal/fixtures"
	"metrics-collector/internal/legacy"
	"metrics-collector/internal/run"
)

// newTestCollector returns a collector (with build, if not nil) that writes to a new temporary directory.
func newTestCollector(t *testing.T, build *run.Build) *collector.Collector {
	return collector.New(filepath.Join(t.TempDir(), "run"), build)
}

// startServer serves the routes for c on a random localhost port. The node id of the test client is 1 (127.0.0.1).
func startServer(t *testing.T, c *collector.Collector) *client.Conn {
	t.Helper()
	l, err := coapNet.NewListenUDP("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	s := NewServer(c)
	go s.Serve(l)
	t.Cleanup(s.Stop)

	// Blocks of 512 bytes, as the devices send them.
	cc, err := udp.Dial(l.LocalAddr().String(), options.WithBlockwise(true, blockwise.SZX512, time.Minute))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { cc.Close() })
	return cc
}

func request(t *testing.T, cc *client.Conn, path string, payload []byte) codes.Code {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	resp, err := cc.Post(ctx, path, message.AppOctets, bytes.NewReader(payload))
	if err != nil {
		t.Fatalf("POST %s: %v", path, err)
	}
	return resp.Code()
}

// postOK posts the payload times times (more than once: as retransmitted after a lost ACK) and expects Changed.
func postOK(t *testing.T, cc *client.Conn, path string, payload []byte, times int) {
	t.Helper()
	for range times {
		if code := request(t, cc, path, payload); code != codes.Changed {
			t.Fatalf("POST %s: %v", path, code)
		}
	}
}

func readResult(t *testing.T, c *collector.Collector, name string) string {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(c.Dir(), name))
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

func TestLegacyUpload(t *testing.T) {
	c := newTestCollector(t, nil)
	cc := startServer(t, c)

	const count = 200 // 1600 bytes per field => 3 chunks of 768 bytes, like the devices send them
	const chunk = 768
	fields := [3][]int64{}
	for i := range count {
		logical := int64(1_000_000_000 + i*1_000_000)
		fields[legacy.FieldLogical] = append(fields[legacy.FieldLogical], logical)
		fields[legacy.FieldPhysical] = append(fields[legacy.FieldPhysical], logical-500+int64(i)) // lag < 0 at first
		fields[legacy.FieldLatency] = append(fields[legacy.FieldLatency], int64(1_500_000_000+i)) // > 1 s
	}
	for f, values := range fields {
		raw := fixtures.I64s(values...)
		for off := 0; off < len(raw); off += chunk {
			times := 1
			if off == 0 {
				times = 2 // a chunk sent twice (as after a lost ACK) must not corrupt the data
			}
			postOK(t, cc, fmt.Sprintf("/m/%d/%d", f, off), raw[off:min(off+chunk, len(raw))], times)
		}
	}
	postOK(t, cc, fmt.Sprintf("/m/done/%d", count), nil, 2) // must not write the results twice

	lines := strings.Split(strings.TrimSpace(readResult(t, c, "1.csv")), "\n")
	if len(lines) != count+1 || lines[0] != "logical,physical,latency,lag" {
		t.Fatalf("unexpected CSV: %d lines, header %q", len(lines), lines[0])
	}
	if lines[1] != "1000000000,999999500,1500000000,-500" {
		t.Fatalf("unexpected first row %q", lines[1])
	}
	last := count - 1
	want := fmt.Sprintf("%d,%d,%d,%d", fields[0][last], fields[1][last], fields[2][last], fields[1][last]-fields[0][last])
	if lines[count] != want {
		t.Fatalf("unexpected last row %q, want %q", lines[count], want)
	}
}

func TestLegacyBadRequests(t *testing.T) {
	cc := startServer(t, newTestCollector(t, nil))
	for _, tc := range []struct {
		path string
		code codes.Code
	}{
		{"/x/0/0", codes.NotFound},
		{"/m/5/0", codes.BadRequest},
		{"/m/tardy/x", codes.NotFound},
		{"/m/0/abc", codes.NotFound},
		{"/m/done/10", codes.BadRequest}, // done without data
		{"/m/startup", codes.BadRequest}, // records with the wrong length
		{"/m/shutdown", codes.BadRequest},
		{"/m/runtime", codes.BadRequest},
	} {
		if code := request(t, cc, tc.path, []byte{1}); code != tc.code {
			t.Errorf("%s: got %v, want %v", tc.path, code, tc.code)
		}
	}
}

// Records are sent in one request each; a retransmitted record must not change anything.
func TestLegacyRecords(t *testing.T) {
	for _, tc := range []struct {
		path, file, want string
		record           []byte
	}{
		{"/m/startup", "1-startup.csv", fixtures.StartupCSV, fixtures.Encode(fixtures.Startup)},
		{"/m/shutdown", "1-shutdown.csv", fixtures.ShutdownCSV, fixtures.Encode(fixtures.Shutdown)},
		{"/m/runtime", "1-runtime.csv", fixtures.RuntimeCSV, fixtures.Encode(fixtures.Runtime())},
	} {
		t.Run(tc.path, func(t *testing.T) {
			c := newTestCollector(t, nil)
			cc := startServer(t, c)
			postOK(t, cc, tc.path, tc.record, 2)
			postOK(t, cc, "/m/done/0", nil, 1)
			if got := readResult(t, c, tc.file); got != tc.want {
				t.Fatalf("got %q, want %q", got, tc.want)
			}
		})
	}
}

// Tardiness values and clock-sync rounds are sent in chunks (reassembled by offset) plus their total count.
func TestLegacyCountedFields(t *testing.T) {
	tardiness := make([]int64, 100) // 800 bytes => 2 chunks of 768 bytes
	wantTardy := "tardy_count,tardiness\n"
	for i := range tardiness {
		tardiness[i] = int64(i+1) * 1_000_000
		wantTardy += fmt.Sprintf("250,%d\n", tardiness[i])
	}
	for _, tc := range []struct {
		name, countPath, file, want string
		field, chunk                int
		raw                         []byte
	}{
		{"tardy", "/m/tardy/250", "1-tardy.csv", wantTardy, legacy.FieldTardiness, 768,
			fixtures.I64s(tardiness...)},
		{"tardy none", "/m/tardy/0", "1-tardy.csv", "tardy_count,tardiness\n0,\n", legacy.FieldTardiness, 768, nil},
		{"clock sync", "/m/clocksync/5", "1-clocksync.csv", fixtures.ClockSyncCSV, legacy.FieldClockSync, 80,
			fixtures.Encode(fixtures.ClockSyncRounds)}, // 120 bytes => 2 chunks
		{"clock sync none", "/m/clocksync/0", "1-clocksync.csv", fixtures.ClockSyncHeader + "0,,,,,,,,,,\n",
			legacy.FieldClockSync, 80, nil}, // e.g. the grandmaster
	} {
		t.Run(tc.name, func(t *testing.T) {
			c := newTestCollector(t, nil)
			cc := startServer(t, c)
			for off := 0; off < len(tc.raw); off += tc.chunk {
				postOK(t, cc, fmt.Sprintf("/m/%d/%d", tc.field, off), tc.raw[off:min(off+tc.chunk, len(tc.raw))], 1)
			}
			postOK(t, cc, tc.countPath, nil, 2)
			postOK(t, cc, "/m/done/0", nil, 1)
			if got := readResult(t, c, tc.file); got != tc.want {
				t.Fatalf("got %q, want %q", got, tc.want)
			}
		})
	}
}

func TestLegacyBuildIDChecked(t *testing.T) {
	c := newTestCollector(t, &run.Build{Name: "Test", ID: 42, IDs: map[uint8]string{1: "a", 2: "b"}})
	cc := startServer(t, c)

	if code := request(t, cc, "/m/build/41", nil); code != codes.Forbidden {
		t.Fatalf("other build id: got %v, want Forbidden", code)
	}
	// firmware without a build id (or that skipped it): rejected at done, nothing is saved
	if code := request(t, cc, "/m/done/0", nil); code != codes.Forbidden {
		t.Fatalf("done without build id: got %v, want Forbidden", code)
	}
	if _, err := os.Stat(c.Dir()); err == nil {
		t.Fatal("results written for a rejected upload")
	}

	postOK(t, cc, "/m/build/42", nil, 1)
	postOK(t, cc, "/m/done/0", nil, 1)
	if !c.Saved(1) || c.Saved(2) {
		t.Fatal("want only node 1 saved")
	}
}
