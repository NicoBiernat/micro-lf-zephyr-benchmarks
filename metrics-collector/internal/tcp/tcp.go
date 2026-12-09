// Package tcp receives uploads via TCP (port 1235). A node sends its encoded upload (package upload) in one
// connection, delimited by its length:
//
//	<length: varint> <upload: length bytes>
//
// The collector answers with one status byte (StatusOK, StatusRejected or StatusBad) and closes the connection. The
// legacy upload (builds before 2026-12-08) has its own port, see legacy.go.
package tcp

import (
	"bufio"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"time"

	"metrics-collector/internal/collector"
)

// Status bytes of the answer.
const (
	StatusOK       = 0 // saved (or saved already)
	StatusRejected = 1 // firmware of another build
	StatusBad      = 2 // not a valid upload
)

// maxUploadSize is the largest upload that is accepted.
const maxUploadSize = 1 << 20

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
	data, err := readUpload(conn)
	if err != nil {
		fmt.Printf("Node %d: %v\n", id, err)
		return // no answer: the node tries again
	}
	fmt.Printf("Node %d: received %d bytes via TCP\n", id, len(data))
	status := byte(StatusOK)
	switch err := c.Receive(id, data); {
	case errors.Is(err, collector.ErrRejected):
		status = StatusRejected
	case err != nil:
		status = StatusBad
	}
	conn.SetWriteDeadline(time.Now().Add(idleTimeout))
	if _, err := conn.Write([]byte{status}); err != nil {
		fmt.Printf("Node %d: %v\n", id, err)
	}
}

// deadlineReader sets the idle timeout before every read.
type deadlineReader struct{ conn net.Conn }

func (r deadlineReader) Read(p []byte) (int, error) {
	r.conn.SetReadDeadline(time.Now().Add(idleTimeout))
	return r.conn.Read(p)
}

// readUpload reads the length and then the upload.
func readUpload(conn net.Conn) ([]byte, error) {
	r := bufio.NewReader(deadlineReader{conn})
	size, err := binary.ReadUvarint(r)
	if err != nil {
		return nil, fmt.Errorf("reading the length of the upload: %w", err)
	}
	if size > maxUploadSize {
		return nil, fmt.Errorf("upload of %d bytes, at most %d are accepted", size, maxUploadSize)
	}
	data := make([]byte, size)
	if n, err := io.ReadFull(r, data); err != nil {
		return nil, fmt.Errorf("%w after %d of %d bytes", err, n, size)
	}
	return data, nil
}
