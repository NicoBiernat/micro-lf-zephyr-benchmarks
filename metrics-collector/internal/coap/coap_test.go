package coap

import (
	"bytes"
	"context"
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

// An upload larger than a block arrives block-wise (the client splits it into blocks of 512 bytes, like the devices)
// and is saved once, also if the node sends it again.
func TestUploadBlockwise(t *testing.T) {
	c := newTestCollector(t, &run.Build{Name: "Test", ID: 42, IDs: map[uint8]string{1: "a"}})
	cc := startServer(t, c)

	var measurements [][3]int64
	for i := range int64(300) {
		measurements = append(measurements, [3]int64{1_000_000_000 + i*1_000_000, 1_000_000_100 + i*1_000_000, 100 + i})
	}
	data := fixtures.Marshal(fixtures.Upload(42, measurements...))
	if len(data) < 5*512 {
		t.Fatalf("upload of %d bytes, want several blocks", len(data))
	}
	postOK(t, cc, "/upload", data, 2)

	lines := strings.Split(strings.TrimSpace(readResult(t, c, "1.csv")), "\n")
	if len(lines) != 301 || lines[300] != "1299000000,1299000100,399,100" {
		t.Fatalf("got %d lines, last %q", len(lines), lines[len(lines)-1])
	}
	if got := readResult(t, c, "1-runtime.csv"); got != fixtures.RuntimeCSV {
		t.Fatalf("runtime: %q", got)
	}
}

func TestUploadChecked(t *testing.T) {
	c := newTestCollector(t, &run.Build{Name: "Test", ID: 42, IDs: map[uint8]string{1: "a"}})
	cc := startServer(t, c)
	if code := request(t, cc, "/upload", fixtures.Marshal(fixtures.Upload(41))); code != codes.Forbidden {
		t.Fatalf("other build: got %v", code)
	}
	if code := request(t, cc, "/upload", []byte{0xff, 0xff}); code != codes.BadRequest {
		t.Fatalf("garbage: got %v", code)
	}
	if c.Saved(1) {
		t.Fatal("saved a rejected upload")
	}
	postOK(t, cc, "/upload", fixtures.Marshal(fixtures.Upload(42)), 1) // fits into one request
	if !c.Saved(1) {
		t.Fatal("not saved")
	}
}
