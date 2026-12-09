// The upload of the firmware before the protobuf upload (builds before 2026-12-08), in the binary format of package
// legacy. A node uploads with confirmable POST requests:
//
//	POST /m/build/<id>              build id of the firmware (0: built without build_benchmark.sh), sent first
//	POST /m/<field>/<byte offset>   payload: chunk of the values of a field (see package legacy)
//	POST /m/startup                 payload: startup record, optional
//	POST /m/shutdown                payload: shutdown record, optional
//	POST /m/runtime                 payload: runtime record, optional
//	POST /m/tardy/<count>           <count> tardy inputs in total, optional
//	POST /m/clocksync/<count>       <count> clock-sync rounds in total, optional
//	POST /m/done/<count>            all chunks sent, <count> measurements are valid
//
// Every request may be retransmitted (after a lost ACK) and is idempotent: chunks are stored by offset, records and
// counts are replaced by the same values, and a retransmitted done does not write the results again.

package coap

import (
	"encoding/binary"
	"fmt"
	"strconv"

	"github.com/plgd-dev/go-coap/v3/message/codes"
	"github.com/plgd-dev/go-coap/v3/mux"

	"metrics-collector/internal/collector"
	"metrics-collector/internal/legacy"
	"metrics-collector/internal/records"
)

// addLegacyRoutes adds the routes of the legacy upload, which deliver to c.
func addLegacyRoutes(r *mux.Router, c *collector.Collector) {
	h := legacyHandlers{c}
	r.HandleFunc("/m/build/{id:[0-9]+}", post(h.build))
	r.HandleFunc("/m/{field:[0-9]+}/{offset:[0-9]+}", post(h.chunk))
	r.HandleFunc("/m/startup", post(h.record(records.Startup{}, func(u *legacy.Upload, b []byte) { u.Startup = b })))
	r.HandleFunc("/m/shutdown",
		post(h.record(records.Shutdown{}, func(u *legacy.Upload, b []byte) { u.Shutdown = b })))
	r.HandleFunc("/m/runtime", post(h.record(records.Runtime{}, func(u *legacy.Upload, b []byte) { u.Runtime = b })))
	r.HandleFunc("/m/tardy/{count:[0-9]+}", post(h.count(func(u *legacy.Upload, n int64) { u.TardyCount = n })))
	r.HandleFunc("/m/clocksync/{count:[0-9]+}",
		post(h.count(func(u *legacy.Upload, n int64) { u.ClockSyncCount = n })))
	r.HandleFunc("/m/done/{count:[0-9]+}", post(h.done))
}

// routeInt returns the numeric route parameter name (the routes only match digits).
func routeInt(r *mux.Message, name string) (int, error) {
	return strconv.Atoi(r.RouteParams.Vars[name])
}

type legacyHandlers struct{ c *collector.Collector }

// build starts an upload: the firmware sends its build id first.
func (h legacyHandlers) build(id uint8, r *mux.Message) codes.Code {
	buildID, err := routeInt(r, "id")
	if err != nil {
		return codes.BadRequest
	}
	return code(h.c.StartUpload(id, int64(buildID)))
}

func (h legacyHandlers) chunk(id uint8, r *mux.Message) codes.Code {
	field, err1 := routeInt(r, "field")
	offset, err2 := routeInt(r, "offset")
	payload, err3 := r.ReadBody()
	if err1 != nil || err2 != nil || err3 != nil || field >= legacy.NumFields {
		return codes.BadRequest
	}
	h.c.Update(id, func(u *legacy.Upload, fresh bool) {
		if fresh {
			fmt.Printf("Node %d: receiving measurements\n", id)
		}
		u.WriteChunk(field, offset, payload)
	})
	return codes.Changed
}

// record stores a record (startup, shutdown or runtime) with set if it has the size of the record type.
func (h legacyHandlers) record(record any, set func(*legacy.Upload, []byte)) handler {
	size := binary.Size(record)
	return func(id uint8, r *mux.Message) codes.Code {
		payload, err := r.ReadBody()
		if err != nil || len(payload) != size {
			return codes.BadRequest
		}
		h.c.Update(id, func(u *legacy.Upload, _ bool) { set(u, payload) })
		return codes.Changed
	}
}

// count stores the total number of tardy inputs or clock-sync rounds with set.
func (h legacyHandlers) count(set func(*legacy.Upload, int64)) handler {
	return func(id uint8, r *mux.Message) codes.Code {
		count, err := routeInt(r, "count")
		if err != nil {
			return codes.BadRequest
		}
		h.c.Update(id, func(u *legacy.Upload, _ bool) { set(u, int64(count)) })
		return codes.Changed
	}
}

// done ends an upload: its results are checked, decoded and saved.
func (h legacyHandlers) done(id uint8, r *mux.Message) codes.Code {
	count, err := routeInt(r, "count")
	if err != nil {
		return codes.BadRequest
	}
	return code(h.c.Finish(id, count))
}
