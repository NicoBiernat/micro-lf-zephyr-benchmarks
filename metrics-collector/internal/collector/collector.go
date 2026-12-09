// Package collector keeps the uploads of all nodes of one run, which arrive via CoAP and TCP, checks that they come
// from the firmware of the run's build and saves their results. Receive takes an upload as the transports deliver
// it (encoded, see package upload); StartUpload, Update, Finish and Accept are for the legacy uploads (package
// legacy).
package collector

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"net"
	"strings"
	"sync"

	"metrics-collector/internal/legacy"
	"metrics-collector/internal/records"
	"metrics-collector/internal/run"
	"metrics-collector/internal/upload"
)

var (
	// ErrRejected: the upload is not from the firmware of the build.
	ErrRejected = errors.New("rejected")
	// ErrBadUpload: the upload is incomplete or inconsistent.
	ErrBadUpload = errors.New("bad upload")
)

// Collector receives the uploads of all nodes of one run and writes their results to its directory.
type Collector struct {
	dir   string     // results directory of the run
	build *run.Build // build of the run, nil without

	mu      sync.Mutex
	uploads map[uint8]*legacy.Upload    // legacy CoAP uploads in progress or done, by node id
	saved   map[uint8]bool              // nodes whose results are saved
	digests map[uint8][sha256.Size]byte // digest of the last saved upload per node (Receive)
}

func New(dir string, build *run.Build) *Collector {
	return &Collector{dir: dir, build: build, uploads: map[uint8]*legacy.Upload{}, saved: map[uint8]bool{},
		digests: map[uint8][sha256.Size]byte{}}
}

// Receive decodes, checks and saves an upload of node id (package upload), as both transports deliver it. A node
// repeats its upload if it did not learn that the collector accepted it (e.g. the last response was lost); the
// same upload again is accepted without saving it twice.
func (c *Collector) Receive(id uint8, data []byte) error {
	buildID, results, err := upload.Decode(data)
	if err != nil {
		fmt.Printf("Node %d: %v\n", id, err)
		return fmt.Errorf("%w: %v", ErrBadUpload, err)
	}
	if err := c.check(id, int64(buildID)); err != nil {
		return err
	}
	digest := sha256.Sum256(data)
	c.mu.Lock()
	defer c.mu.Unlock()
	if last, ok := c.digests[id]; ok && last == digest {
		fmt.Printf("Node %d: the same upload again, saved already\n", id)
		return nil
	}
	c.saveLocked(id, results)
	c.digests[id] = digest
	return nil
}

// Dir is the results directory of the run.
func (c *Collector) Dir() string { return c.dir }

// StartUpload starts a legacy CoAP upload of node id with the build id of its firmware (it starts with it).
func (c *Collector) StartUpload(id uint8, buildID int64) error {
	if err := c.check(id, buildID); err != nil {
		return err
	}
	c.Update(id, func(u *legacy.Upload, _ bool) { u.BuildID = buildID })
	return nil
}

// Update changes the upload of node id with fn. It starts a new one (fresh = true) if the node has none or its last
// one is saved already (the node uploads again).
func (c *Collector) Update(id uint8, fn func(u *legacy.Upload, fresh bool)) {
	c.mu.Lock()
	defer c.mu.Unlock()
	u := c.uploads[id]
	fresh := u == nil || u.Saved
	if fresh {
		u = legacy.New()
		c.uploads[id] = u
	}
	fn(u, fresh)
}

// Finish ends the upload of node id, of which count measurements are valid: it is checked, decoded and saved.
// Finishing a saved upload again (a retransmission) does nothing.
func (c *Collector) Finish(id uint8, count int) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	u := c.uploads[id]
	if u == nil {
		if count != 0 {
			fmt.Printf("Node %d: done without data\n", id)
			return ErrBadUpload
		}
		u = legacy.New()
		c.uploads[id] = u
	}
	if u.Saved {
		return nil
	}
	if err := c.check(id, u.BuildID); err != nil { // e.g. firmware without build id
		return err
	}
	results, err := u.Decode(count)
	if err != nil {
		fmt.Printf("Node %d: %v\n", id, err)
		return fmt.Errorf("%w: %v", ErrBadUpload, err)
	}
	c.saveLocked(id, results)
	u.Saved = true
	return nil
}

// Accept saves the complete results of node id, which a legacy TCP upload delivers at once, if they come from the
// firmware of the build.
func (c *Collector) Accept(id uint8, buildID int64, r *records.Results) error {
	if err := c.check(id, buildID); err != nil {
		return err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	c.saveLocked(id, r)
	return nil
}

// Saved reports whether the results of node id are saved.
func (c *Collector) Saved(id uint8) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.saved[id]
}

// check returns ErrRejected if the upload of node id is not from the firmware of the build.
func (c *Collector) check(id uint8, buildID int64) error {
	if err := c.build.Check(id, buildID); err != nil {
		fmt.Println("REJECTED:", err)
		return fmt.Errorf("%w: %v", ErrRejected, err)
	}
	return nil
}

// saveLocked writes the results of node id and reports which federates of the build are still missing. c.mu must
// be held.
func (c *Collector) saveLocked(id uint8, r *records.Results) {
	if err := r.Save(c.dir, id); err != nil {
		fmt.Printf("Node %d: %v\n", id, err)
	}
	fmt.Printf("Node %d: saved %d measurements\n", id, len(r.Measurements.Logical))
	c.saved[id] = true
	if c.build == nil {
		return
	}
	missing := c.build.Missing(c.saved)
	switch {
	case len(missing) == 0:
		fmt.Printf("All %d federates of %s uploaded\n", len(c.build.IDs), c.build.Name)
	case len(missing) <= 10:
		fmt.Printf("%d/%d federates uploaded, waiting for %s\n", len(c.saved), len(c.build.IDs),
			strings.Join(missing, ", "))
	default:
		fmt.Printf("%d/%d federates uploaded\n", len(c.saved), len(c.build.IDs))
	}
}

// NodeID returns the node id of a client: the last byte of its IPv4 address. Other clients are not accepted.
func NodeID(addr net.Addr) (uint8, bool) {
	var ip net.IP
	switch a := addr.(type) {
	case *net.UDPAddr:
		ip = a.IP
	case *net.TCPAddr:
		ip = a.IP
	}
	if ip.To4() == nil {
		return 0, false
	}
	return ip.To4()[3], true
}
