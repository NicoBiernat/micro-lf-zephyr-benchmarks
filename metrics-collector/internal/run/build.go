// Package run describes a benchmark run: the build directory of build_benchmark.sh that the devices were updated
// from (build.json), the run.json for the analysis and the results directory.
package run

import (
	"encoding/json"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"slices"
)

// Build is build.json of a build directory.
type Build struct {
	Path string
	Raw  map[string]any // all of build.json, copied into run.json
	Name string
	ID   uint32
	IDs  map[uint8]string // node id -> federate name
	// NativeCoAP: a federate runs on this host with a CoAP channel. Its channel serves CoAP on UDP port 5683 of the
	// host, so the collector must leave that port to it (see main.go).
	NativeCoAP bool
}

// ReadBuild reads build.json of the build directory dir.
func ReadBuild(dir string) (*Build, error) {
	data, err := os.ReadFile(filepath.Join(dir, "build.json"))
	if err != nil {
		return nil, err
	}
	var b struct {
		Name      string `json:"name"`
		BuildID   uint32 `json:"build_id"`
		Channel   string `json:"channel"`
		Federates []struct {
			ID       uint8  `json:"id"`
			Federate string `json:"federate"`
			Platform string `json:"platform"`
		} `json:"federates"`
	}
	if err := json.Unmarshal(data, &b); err != nil {
		return nil, fmt.Errorf("%s/build.json: %w", dir, err)
	}
	if b.Name == "" || b.BuildID == 0 || len(b.Federates) == 0 {
		return nil, fmt.Errorf("%s/build.json: name, build_id or federates missing (build not finished?)", dir)
	}
	build := &Build{Path: dir, Name: b.Name, ID: b.BuildID, IDs: map[uint8]string{}}
	for _, f := range b.Federates {
		build.IDs[f.ID] = f.Federate
		if f.Platform == "native" && b.Channel == "coap" {
			build.NativeCoAP = true
		}
	}
	if err := json.Unmarshal(data, &build.Raw); err != nil {
		return nil, err
	}
	return build, nil
}

// Check returns an error if the upload of node id (with the build id of its firmware, -1 if it sent none) is not
// from the firmware of this build. Without a build (nil), every upload is accepted.
func (b *Build) Check(id uint8, buildID int64) error {
	if b == nil {
		return nil
	}
	if _, ok := b.IDs[id]; !ok {
		return fmt.Errorf("node %d is not a federate of build %s", id, b.Name)
	}
	if buildID != int64(b.ID) {
		return fmt.Errorf("node %d runs firmware with build id %d, expected %d (%s): not updated?", id, buildID,
			b.ID, b.Name)
	}
	return nil
}

// Missing returns "<id> (<federate>)" of the federates that are not saved yet, by id.
func (b *Build) Missing(saved map[uint8]bool) []string {
	var missing []string
	for _, id := range slices.Sorted(maps.Keys(b.IDs)) {
		if !saved[id] {
			missing = append(missing, fmt.Sprintf("%d (%s)", id, b.IDs[id]))
		}
	}
	return missing
}
