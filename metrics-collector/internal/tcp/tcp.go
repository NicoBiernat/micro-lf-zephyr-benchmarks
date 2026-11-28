// Package tcp receives uploads via TCP (port 1234). A node uploads everything in one connection and closes it:
//
//	<build id: uint32> <count: uint32> <logical: count x int64> <physical> <latency>
//	<tardy count: uint32> <stored: uint32> <tardiness: stored x int64>
//	<clock-sync rounds: uint32> <stored: uint32> <stored x records.ClockSyncRound>
//	[<startup record>] [<shutdown record>]  (told apart by the number of remaining bytes)
//	[<runtime record> <its length: uint32> <RuntimeMagic: uint32>]  (a footer, so uploads without it parse)
package tcp

import (
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"time"

	"metrics-collector/internal/collector"
	"metrics-collector/internal/records"
	"metrics-collector/internal/upload"
)

// RuntimeMagic ("RNT1") ends an upload with a runtime record.
const RuntimeMagic = 0x31544e52

// idleTimeout ends an upload that made no progress for this long. It restarts with every received chunk, so a slow
// upload (e.g. a device whose network buffers are still held by closing federate connections) is not cut off,
// while a stalled one does not block forever.
const idleTimeout = 10 * time.Second

// Serve accepts uploads on l and delivers them to c, until l is closed.
func Serve(l net.Listener, c *collector.Collector) {
	for {
		conn, err := l.Accept()
		if err != nil {
			fmt.Println(err)
			return
		}
		go handle(conn, c)
	}
}

func handle(conn net.Conn, c *collector.Collector) {
	defer conn.Close()
	id, ok := collector.NodeID(conn.RemoteAddr())
	if !ok {
		fmt.Println("non-IPv4 client")
		return
	}
	fmt.Printf("Node %d: connected via TCP\n", id)

	data, err := read(conn)
	if err != nil {
		fmt.Printf("Node %d: %v after %d bytes\n", id, err, len(data))
		return
	}
	buildID, results, err := Parse(data)
	if err != nil {
		fmt.Printf("Node %d: %v\n", id, err)
		return
	}
	c.Accept(id, int64(buildID), results) // reports a rejected upload itself
}

// read reads until the device closes the connection. On error, it returns the bytes received so far.
func read(conn net.Conn) ([]byte, error) {
	var data []byte
	buf := make([]byte, 4096)
	for {
		conn.SetReadDeadline(time.Now().Add(idleTimeout))
		n, err := conn.Read(buf)
		data = append(data, buf[:n]...)
		if err == io.EOF {
			return data, nil
		}
		if err != nil {
			return data, err
		}
	}
}

// Parse parses an upload into the build id of the firmware and the results.
func Parse(data []byte) (uint32, *records.Results, error) {
	data, runtime := splitRuntimeRecord(data)
	r := &reader{data: data}
	u := upload.New()
	u.Runtime = runtime
	buildID := r.uint32("the build id")
	count := int(r.uint32("the measurement count"))
	for _, f := range []int{upload.FieldLogical, upload.FieldPhysical, upload.FieldLatency} {
		u.Fields[f] = r.bytes(count*8, fmt.Sprintf("%d measurements", count))
	}
	u.TardyCount = int64(r.uint32("the tardy count"))
	stored := int(r.uint32("the number of tardiness values"))
	u.Fields[upload.FieldTardiness] = r.bytes(stored*8, fmt.Sprintf("%d tardiness values", stored))
	u.ClockSyncCount = int64(r.uint32("the clock-sync count"))
	stored = int(r.uint32("the number of clock-sync records"))
	u.Fields[upload.FieldClockSync] = r.bytes(stored*binary.Size(records.ClockSyncRound{}),
		fmt.Sprintf("%d clock-sync records", stored))
	if r.err != nil {
		return 0, nil, r.err
	}

	// The startup and shutdown records are optional and of different sizes, so the remaining bytes tell them apart.
	rest := data[r.pos:]
	startup, shutdown := binary.Size(records.Startup{}), binary.Size(records.Shutdown{})
	switch len(rest) {
	case 0:
	case startup:
		u.Startup = rest
	case shutdown:
		u.Shutdown = rest
	case startup + shutdown:
		u.Startup, u.Shutdown = rest[:startup], rest[startup:]
	default:
		return 0, nil, fmt.Errorf("received %d bytes after the clock-sync records, expected 0, %d (startup record), "+
			"%d (shutdown record) or %d (both)", len(rest), startup, shutdown, startup+shutdown)
	}
	results, err := u.Decode(count)
	return buildID, results, err
}

// splitRuntimeRecord removes the runtime record and its footer (<length: uint32> <RuntimeMagic: uint32>) from the
// end of an upload. Without the footer (older firmware), the data is returned unchanged and the record is nil.
func splitRuntimeRecord(data []byte) ([]byte, []byte) {
	size := binary.Size(records.Runtime{})
	n := len(data)
	if n < size+8 || binary.LittleEndian.Uint32(data[n-4:]) != RuntimeMagic ||
		binary.LittleEndian.Uint32(data[n-8:n-4]) != uint32(size) {
		return data, nil
	}
	start := n - 8 - size
	return data[:start], data[start : n-8]
}

// reader reads the parts of an upload one after the other. After the first error (the upload is too short), it
// returns zero values, so the error is checked once at the end.
type reader struct {
	data []byte
	pos  int
	err  error
}

func (r *reader) bytes(n int, what string) []byte {
	if r.err != nil {
		return nil
	}
	if len(r.data)-r.pos < n {
		r.err = fmt.Errorf("received %d bytes, expected at least %d for %s", len(r.data), r.pos+n, what)
		return nil
	}
	r.pos += n
	return r.data[r.pos-n : r.pos]
}

func (r *reader) uint32(what string) uint32 {
	if b := r.bytes(4, what); b != nil {
		return binary.LittleEndian.Uint32(b)
	}
	return 0
}
