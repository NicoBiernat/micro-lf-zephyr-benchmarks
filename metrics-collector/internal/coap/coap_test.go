package coap

import (
	"strings"
	"testing"

	"github.com/plgd-dev/go-coap/v3/message/codes"

	"metrics-collector/internal/fixtures"
	"metrics-collector/internal/run"
)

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
