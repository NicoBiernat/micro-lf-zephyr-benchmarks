package collector

import (
	"errors"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"metrics-collector/internal/fixtures"
	"metrics-collector/internal/run"
)

func testBuild() *run.Build {
	return &run.Build{Name: "Test", ID: 42, IDs: map[uint8]string{1: "a", 2: "b"}}
}

func TestNodeID(t *testing.T) {
	for _, tc := range []struct {
		addr net.Addr
		id   uint8
		ok   bool
	}{
		{&net.UDPAddr{IP: net.IPv4(192, 168, 1, 13)}, 13, true},
		{&net.TCPAddr{IP: net.IPv4(192, 168, 1, 131)}, 131, true},
		{&net.TCPAddr{IP: net.ParseIP("::1")}, 0, false},
		{&net.UnixAddr{}, 0, false},
	} {
		if id, ok := NodeID(tc.addr); id != tc.id || ok != tc.ok {
			t.Errorf("%v: got %d, %v", tc.addr, id, ok)
		}
	}
}

func TestReceive(t *testing.T) {
	c := New(filepath.Join(t.TempDir(), "run"), testBuild())
	data := fixtures.Marshal(fixtures.Upload(42, [3]int64{1, 2, 3}))
	if err := c.Receive(3, data); !errors.Is(err, ErrRejected) {
		t.Fatalf("node of another build: got %v", err)
	}
	if err := c.Receive(1, fixtures.Marshal(fixtures.Upload(41))); !errors.Is(err, ErrRejected) {
		t.Fatalf("other build id: got %v", err)
	}
	if err := c.Receive(1, []byte{0xff}); !errors.Is(err, ErrBadUpload) {
		t.Fatalf("garbage: got %v", err)
	}
	for range 2 { // the same upload again is not saved twice (<id>.csv is appended to)
		if err := c.Receive(1, data); err != nil {
			t.Fatal(err)
		}
	}
	if got, _ := os.ReadFile(filepath.Join(c.Dir(), "1.csv")); string(got) != "logical,physical,latency,lag\n1,2,3,1\n" {
		t.Fatalf("got %q", got)
	}
	// Another upload of the same node (e.g. a second run on the same collector) is saved.
	if err := c.Receive(1, fixtures.Marshal(fixtures.Upload(42, [3]int64{4, 5, 6}))); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(filepath.Join(c.Dir(), "1.csv")); !strings.HasSuffix(string(got), "4,5,6,1\n") {
		t.Fatalf("got %q", got)
	}
}
