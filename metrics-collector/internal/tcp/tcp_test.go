package tcp

import (
	"encoding/binary"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"metrics-collector/internal/collector"
	"metrics-collector/internal/fixtures"
	"metrics-collector/internal/run"
)

func startServer(t *testing.T, c *collector.Collector) string {
	t.Helper()
	l, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { l.Close() })
	go Serve(l, c)
	return l.Addr().String()
}

// send sends the length prefix of length bytes, then data, and returns the status byte, -1 if there is none.
func send(t *testing.T, addr string, length int, data []byte) int {
	t.Helper()
	conn, err := net.Dial("tcp4", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.Write(binary.AppendUvarint(nil, uint64(length)))
	conn.Write(data)
	conn.(*net.TCPConn).CloseWrite() // a node that breaks off sends no more
	conn.SetReadDeadline(time.Now().Add(5 * time.Second))
	var status [1]byte
	if _, err := io.ReadFull(conn, status[:]); err != nil {
		return -1
	}
	return int(status[0])
}

func TestServe(t *testing.T) {
	c := collector.New(filepath.Join(t.TempDir(), "run"), &run.Build{Name: "Test", ID: 42, IDs: map[uint8]string{1: "a"}})
	addr := startServer(t, c)
	data := fixtures.Marshal(fixtures.Upload(42, [3]int64{100, 90, 5}, [3]int64{200, 210, 6}))

	other := fixtures.Marshal(fixtures.Upload(41))
	if got := send(t, addr, len(other), other); got != StatusRejected {
		t.Fatalf("other build: status %d", got)
	}
	if got := send(t, addr, 2, []byte{0xff, 0xff}); got != StatusBad {
		t.Fatalf("garbage: status %d", got)
	}
	if got := send(t, addr, len(data), data[:len(data)/2]); got != -1 {
		t.Fatalf("truncated: status %d", got)
	}
	for range 2 { // repeated (the answer got lost): saved once
		if got := send(t, addr, len(data), data); got != StatusOK {
			t.Fatalf("status %d", got)
		}
	}
	got, err := os.ReadFile(filepath.Join(c.Dir(), "1.csv"))
	if err != nil || string(got) != "logical,physical,latency,lag\n100,90,5,-10\n200,210,6,10\n" {
		t.Fatalf("got %q (%v)", got, err)
	}
	if got, _ := os.ReadFile(filepath.Join(c.Dir(), "1-clocksync.csv")); string(got) != fixtures.ClockSyncCSV {
		t.Fatalf("clock sync %q", got)
	}
}

func TestReadUploadTooLarge(t *testing.T) {
	c := collector.New(filepath.Join(t.TempDir(), "run"), nil)
	addr := startServer(t, c)
	conn, err := net.Dial("tcp4", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.Write(binary.AppendUvarint(nil, maxUploadSize+1))
	conn.SetReadDeadline(time.Now().Add(5 * time.Second))
	if _, err := conn.Read(make([]byte, 1)); err == nil || !strings.Contains(err.Error(), "EOF") &&
		!strings.Contains(err.Error(), "reset") {
		t.Fatalf("got %v, want the connection closed without an answer", err)
	}
}
