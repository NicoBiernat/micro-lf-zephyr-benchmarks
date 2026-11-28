// Package coap receives uploads via CoAP (UDP port 5683). A node uploads with confirmable POST requests:
//
//	POST /m/build/<id>              build id of the firmware (0: built without build_benchmark.sh), sent first
//	POST /m/<field>/<byte offset>   payload: chunk of the values of a field (see package upload)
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
	"errors"
	"fmt"
	"strconv"

	"github.com/plgd-dev/go-coap/v3/message"
	"github.com/plgd-dev/go-coap/v3/message/codes"
	"github.com/plgd-dev/go-coap/v3/mux"

	"metrics-collector/internal/collector"
	"metrics-collector/internal/records"
	"metrics-collector/internal/upload"
)

// NewRouter returns the routes of the upload, which deliver to c.
func NewRouter(c *collector.Collector) *mux.Router {
	h := handlers{c}
	r := mux.NewRouter()
	r.HandleFunc("/m/build/{id:[0-9]+}", post(h.build))
	r.HandleFunc("/m/{field:[0-9]+}/{offset:[0-9]+}", post(h.chunk))
	r.HandleFunc("/m/startup", post(h.record(records.Startup{}, func(u *upload.Upload, b []byte) { u.Startup = b })))
	r.HandleFunc("/m/shutdown",
		post(h.record(records.Shutdown{}, func(u *upload.Upload, b []byte) { u.Shutdown = b })))
	r.HandleFunc("/m/runtime", post(h.record(records.Runtime{}, func(u *upload.Upload, b []byte) { u.Runtime = b })))
	r.HandleFunc("/m/tardy/{count:[0-9]+}", post(h.count(func(u *upload.Upload, n int64) { u.TardyCount = n })))
	r.HandleFunc("/m/clocksync/{count:[0-9]+}",
		post(h.count(func(u *upload.Upload, n int64) { u.ClockSyncCount = n })))
	r.HandleFunc("/m/done/{count:[0-9]+}", post(h.done))
	return r
}

// handler handles a POST request of node id and returns the response code.
type handler func(id uint8, r *mux.Message) codes.Code

// post accepts only POST requests from IPv4 clients (node ids) and responds with the code of h.
func post(h handler) func(mux.ResponseWriter, *mux.Message) {
	return func(w mux.ResponseWriter, r *mux.Message) {
		code := codes.BadRequest
		if id, ok := collector.NodeID(w.Conn().RemoteAddr()); ok && r.Code() == codes.POST {
			code = h(id, r)
		}
		if err := w.SetResponse(code, message.TextPlain, nil); err != nil {
			fmt.Println(err)
		}
	}
}

// routeInt returns the numeric route parameter name (the routes only match digits).
func routeInt(r *mux.Message, name string) (int, error) {
	return strconv.Atoi(r.RouteParams.Vars[name])
}

// code maps an error of the collector to a response code.
func code(err error) codes.Code {
	switch {
	case err == nil:
		return codes.Changed
	case errors.Is(err, collector.ErrRejected):
		return codes.Forbidden // the node reports a failed upload, so it never reaches the results
	default:
		return codes.BadRequest
	}
}

type handlers struct{ c *collector.Collector }

// build starts an upload: the firmware sends its build id first.
func (h handlers) build(id uint8, r *mux.Message) codes.Code {
	buildID, err := routeInt(r, "id")
	if err != nil {
		return codes.BadRequest
	}
	return code(h.c.StartUpload(id, int64(buildID)))
}

func (h handlers) chunk(id uint8, r *mux.Message) codes.Code {
	field, err1 := routeInt(r, "field")
	offset, err2 := routeInt(r, "offset")
	payload, err3 := r.ReadBody()
	if err1 != nil || err2 != nil || err3 != nil || field >= upload.NumFields {
		return codes.BadRequest
	}
	h.c.Update(id, func(u *upload.Upload, fresh bool) {
		if fresh {
			fmt.Printf("Node %d: receiving measurements\n", id)
		}
		u.WriteChunk(field, offset, payload)
	})
	return codes.Changed
}

// record stores a record (startup, shutdown or runtime) with set if it has the size of the record type.
func (h handlers) record(record any, set func(*upload.Upload, []byte)) handler {
	size := binary.Size(record)
	return func(id uint8, r *mux.Message) codes.Code {
		payload, err := r.ReadBody()
		if err != nil || len(payload) != size {
			return codes.BadRequest
		}
		h.c.Update(id, func(u *upload.Upload, _ bool) { set(u, payload) })
		return codes.Changed
	}
}

// count stores the total number of tardy inputs or clock-sync rounds with set.
func (h handlers) count(set func(*upload.Upload, int64)) handler {
	return func(id uint8, r *mux.Message) codes.Code {
		count, err := routeInt(r, "count")
		if err != nil {
			return codes.BadRequest
		}
		h.c.Update(id, func(u *upload.Upload, _ bool) { set(u, int64(count)) })
		return codes.Changed
	}
}

// done ends an upload: its results are checked, decoded and saved.
func (h handlers) done(id uint8, r *mux.Message) codes.Code {
	count, err := routeInt(r, "count")
	if err != nil {
		return codes.BadRequest
	}
	return code(h.c.Finish(id, count))
}
