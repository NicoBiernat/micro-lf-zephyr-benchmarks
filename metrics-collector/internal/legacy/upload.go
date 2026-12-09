// Package legacy holds the raw data of an upload in the binary format of the firmware before the protobuf upload
// (builds before 2026-12-08, see internal/coap/legacy.go and internal/tcp/legacy.go), as it arrives, the same for
// both transports:
//
//   - the build id of the firmware (0: built without build_benchmark.sh)
//   - fields 0-2: <count> logical times, physical times and latencies (int64, ns), the measurements
//   - the number of tardy inputs and field 3: the stored tardiness values (int64, ns, at most that number)
//   - the number of clock-sync rounds and field 4: the stored clock-sync rounds (records.ClockSyncRound)
//   - optional fixed-size records: startup, shutdown and runtime (see package records)
package legacy

import (
	"errors"

	"metrics-collector/internal/records"
)

// Fields of an upload.
const (
	FieldLogical   = 0
	FieldPhysical  = 1
	FieldLatency   = 2
	FieldTardiness = 3
	FieldClockSync = 4
	NumFields      = 5 // fields that can be uploaded in chunks via CoAP
)

// Upload is the raw data of one node, as it arrives (via CoAP in any order, possibly retransmitted).
type Upload struct {
	Fields         [NumFields][]byte // raw bytes per field
	Startup        []byte            // raw records, nil if the node did not send them
	Shutdown       []byte
	Runtime        []byte
	TardyCount     int64 // number of tardy inputs, -1 if the node did not send it
	ClockSyncCount int64 // number of clock-sync rounds, -1 if the node did not send it
	BuildID        int64 // build id of the firmware, -1 if the node did not send it
	Saved          bool  // the results of this upload are written
}

func New() *Upload { return &Upload{TardyCount: -1, ClockSyncCount: -1, BuildID: -1} }

// WriteChunk stores a chunk of a field at its byte offset. Chunks are stored by offset, so a retransmitted chunk is
// harmless.
func (u *Upload) WriteChunk(field, offset int, chunk []byte) {
	end := offset + len(chunk)
	if end > len(u.Fields[field]) {
		grown := make([]byte, end)
		copy(grown, u.Fields[field])
		u.Fields[field] = grown
	}
	copy(u.Fields[field][offset:end], chunk)
}

// Decode checks and decodes the upload, of which count measurements are valid.
func (u *Upload) Decode(count int) (*records.Results, error) {
	var r records.Results
	var errs [6]error
	r.Measurements, errs[0] = records.DecodeMeasurements(u.Fields[FieldLogical], u.Fields[FieldPhysical],
		u.Fields[FieldLatency], count)
	r.Tardy, errs[1] = records.DecodeCounted[int64](u.TardyCount, u.Fields[FieldTardiness], "tardiness values",
		"tardy inputs")
	r.ClockSync, errs[2] = records.DecodeCounted[records.ClockSyncRound](u.ClockSyncCount,
		u.Fields[FieldClockSync], "clock-sync records", "rounds")
	r.Startup, errs[3] = records.DecodeRecord[records.Startup](u.Startup, "startup record")
	r.Shutdown, errs[4] = records.DecodeRecord[records.Shutdown](u.Shutdown, "shutdown record")
	r.Runtime, errs[5] = records.DecodeRuntime(u.Runtime)
	if err := errors.Join(errs[:]...); err != nil {
		return nil, err
	}
	return &r, nil
}
