// Package coap receives uploads via CoAP (UDP port 5683). A node sends its encoded upload (package upload) with
// confirmable POST requests:
//
//	POST /upload   payload: the upload, in Block1 blocks (RFC 7959) if it is larger than one block
//
// go-coap reassembles the blocks (it answers every block but the last one with 2.31 Continue) and answers a
// retransmitted request (same message id, after a lost ACK) from its cache, so the handler gets each upload once, as
// a whole. It answers with 2.04 Changed (saved), 4.03 Forbidden (firmware of another build) or 4.00 Bad Request.
// The routes of the legacy upload (builds before 2026-12-08) are in legacy.go.
package coap

import (
	"errors"
	"fmt"
	"time"

	"github.com/plgd-dev/go-coap/v3/message"
	"github.com/plgd-dev/go-coap/v3/message/codes"
	"github.com/plgd-dev/go-coap/v3/mux"
	"github.com/plgd-dev/go-coap/v3/net/blockwise"
	"github.com/plgd-dev/go-coap/v3/options"
	"github.com/plgd-dev/go-coap/v3/udp"
	"github.com/plgd-dev/go-coap/v3/udp/server"

	"metrics-collector/internal/collector"
)

const (
	// maxUploadSize is the largest upload (all blocks together); go-coap's default of 64 KiB would limit the number of
	// measurements per federate.
	maxUploadSize = 1 << 20
	// blockTimeout ends a block-wise transfer whose next block does not arrive for this long. A device retransmits a
	// block for up to ~45 s (CoAP's default MAX_TRANSMIT_SPAN) before it gives up.
	blockTimeout = time.Minute
)

// NewServer returns a CoAP server for the uploads to c (serve it with Serve on a UDP listener).
func NewServer(c *collector.Collector) *server.Server {
	return udp.NewServer(options.WithMux(NewRouter(c)), options.WithMaxMessageSize(maxUploadSize),
		options.WithBlockwise(true, blockwise.SZX1024, blockTimeout))
}

// NewRouter returns the routes of the upload (and of the legacy upload), which deliver to c.
func NewRouter(c *collector.Collector) *mux.Router {
	r := mux.NewRouter()
	r.HandleFunc("/upload", post(func(id uint8, r *mux.Message) codes.Code {
		data, err := r.ReadBody()
		if err != nil {
			return codes.BadRequest
		}
		fmt.Printf("Node %d: received %d bytes via CoAP\n", id, len(data))
		return code(c.Receive(id, data))
	}))
	addLegacyRoutes(r, c)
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
