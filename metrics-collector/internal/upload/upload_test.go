package upload

import (
	"bytes"
	"strings"
	"testing"

	"metrics-collector/internal/fixtures"
)

func TestWriteChunk(t *testing.T) {
	u := New()
	u.WriteChunk(FieldLogical, 4, []byte{5, 6})
	u.WriteChunk(FieldLogical, 0, []byte{1, 2, 3, 4})
	u.WriteChunk(FieldLogical, 4, []byte{5, 6}) // retransmitted
	if !bytes.Equal(u.Fields[FieldLogical], []byte{1, 2, 3, 4, 5, 6}) {
		t.Fatalf("got %v", u.Fields[FieldLogical])
	}
}

func TestDecode(t *testing.T) {
	u := New()
	u.Fields[FieldLogical], u.Fields[FieldPhysical], u.Fields[FieldLatency] = fixtures.I64s(100), fixtures.I64s(90),
		fixtures.I64s(5)
	u.Startup = fixtures.Encode(fixtures.Startup)
	r, err := u.Decode(1)
	if err != nil {
		t.Fatal(err)
	}
	if r.Measurements.Physical[0] != 90 || *r.Startup != fixtures.Startup || r.Tardy != nil || r.ClockSync != nil ||
		r.Shutdown != nil || r.Runtime != nil {
		t.Fatalf("unexpected results %+v", r)
	}

	u.Fields[FieldTardiness] = fixtures.I64s(10) // tardiness values without the number of tardy inputs
	u.Shutdown = []byte{1}                       // and a short shutdown record: both are reported
	if _, err := u.Decode(1); err == nil || !strings.Contains(err.Error(), "shutdown") {
		t.Fatalf("got %v, want errors for tardiness and shutdown", err)
	}
	if _, err := New().Decode(1); err == nil {
		t.Fatal("decoded 1 measurement without data")
	}
}
