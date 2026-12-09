package collector

import (
	"errors"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"metrics-collector/internal/fixtures"
	"metrics-collector/internal/legacy"
	"metrics-collector/internal/records"
	"metrics-collector/internal/run"
)

func testBuild() *run.Build {
	return &run.Build{Name: "Test", ID: 42, IDs: map[uint8]string{1: "a", 2: "b"}}
}

func TestFinish(t *testing.T) {
	c := New(filepath.Join(t.TempDir(), "run"), testBuild())
	if err := c.Finish(1, 3); !errors.Is(err, ErrBadUpload) {
		t.Fatalf("done without data: got %v", err)
	}
	if err := c.Finish(1, 0); !errors.Is(err, ErrRejected) { // firmware without build id
		t.Fatalf("done without build id: got %v", err)
	}
	if err := c.StartUpload(1, 41); !errors.Is(err, ErrRejected) {
		t.Fatalf("other build id: got %v", err)
	}
	if _, err := os.Stat(c.Dir()); err == nil {
		t.Fatal("results written for a rejected upload")
	}

	if err := c.StartUpload(1, 42); err != nil {
		t.Fatal(err)
	}
	c.Update(1, func(u *legacy.Upload, fresh bool) {
		if fresh {
			t.Error("the upload started by StartUpload is not continued")
		}
		u.Fields[legacy.FieldLogical] = fixtures.I64s(1) // only one of the three measurement fields
	})
	if err := c.Finish(1, 1); !errors.Is(err, ErrBadUpload) {
		t.Fatalf("incomplete upload: got %v", err)
	}
	c.Update(1, func(u *legacy.Upload, _ bool) {
		u.Fields[legacy.FieldPhysical], u.Fields[legacy.FieldLatency] = fixtures.I64s(2), fixtures.I64s(3)
	})
	for range 2 { // a retransmitted done must not write the results twice
		if err := c.Finish(1, 1); err != nil {
			t.Fatal(err)
		}
	}
	if !c.Saved(1) || c.Saved(2) {
		t.Fatal("want only node 1 saved")
	}
	if data, _ := os.ReadFile(filepath.Join(c.Dir(), "1.csv")); string(data) != "logical,physical,latency,lag\n1,2,3,1\n" {
		t.Fatalf("got %q", data)
	}
	c.Update(1, func(_ *legacy.Upload, fresh bool) {
		if !fresh {
			t.Error("a saved upload is continued instead of starting a new one")
		}
	})
}

func TestAccept(t *testing.T) {
	c := New(filepath.Join(t.TempDir(), "run"), testBuild())
	r := &records.Results{Measurements: &records.Measurements{}}
	if err := c.Accept(3, 42, r); !errors.Is(err, ErrRejected) {
		t.Fatalf("node of another build: got %v", err)
	}
	if err := c.Accept(2, 42, r); err != nil || !c.Saved(2) {
		t.Fatalf("got %v, saved %v", err, c.Saved(2))
	}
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
