// Package records decodes the records that a node uploads (measurements, tardy inputs, clock-sync rounds, startup,
// shutdown and runtime record) and writes them as one CSV file per kind and node:
//
//	<id>.csv            measurements (measurements.go)
//	<id>-tardy.csv      tardy (STP-violating) inputs (measurements.go)
//	<id>-clocksync.csv  clock-sync rounds (clocksync.go)
//	<id>-startup.csv    startup record (lifecycle.go)
//	<id>-shutdown.csv   shutdown record (lifecycle.go)
//	<id>-runtime.csv    runtime record: dropped messages, CPU and stack use, CoAP and network counters (runtime.go)
//
// The records are decoded from the upload (package upload) or, for the legacy upload, from their little-endian
// binary layout (package legacy; the field order and sizes of the types here are that layout).
package records

import (
	"encoding/csv"
	"errors"
	"os"
	"path/filepath"
	"strconv"
)

// Results are the decoded results of one node. Everything except the measurements is optional (nil if the node did
// not send it).
type Results struct {
	Measurements *Measurements
	Tardy        *Counted[int64]
	ClockSync    *Counted[ClockSyncRound]
	Startup      *Startup
	Shutdown     *Shutdown
	Runtime      *Runtime
}

// Tables returns the CSV files of the results.
func (r *Results) Tables() []Table {
	tables := []Table{r.Measurements.Table()}
	if r.Tardy != nil {
		tables = append(tables, TardyTable(r.Tardy))
	}
	if r.ClockSync != nil {
		tables = append(tables, ClockSyncTable(r.ClockSync))
	}
	if r.Startup != nil {
		tables = append(tables, r.Startup.Table())
	}
	if r.Shutdown != nil {
		tables = append(tables, r.Shutdown.Table())
	}
	if r.Runtime != nil {
		tables = append(tables, r.Runtime.Table())
	}
	return tables
}

// Save writes the CSV files of node id to dir.
func (r *Results) Save(dir string, id uint8) error {
	if err := os.MkdirAll(dir, 0755); err != nil {
		return err
	}
	var errs []error
	for _, t := range r.Tables() {
		errs = append(errs, t.Write(dir, id))
	}
	return errors.Join(errs...)
}

// Table is one CSV file of a node: <id>.csv, or <id>-<suffix>.csv.
type Table struct {
	Suffix string
	Header []string
	Rows   [][]string
	Append bool // append to the file (with another header) instead of replacing it
}

// Write writes the table to dir as a file of node id.
func (t Table) Write(dir string, id uint8) error {
	name := strconv.Itoa(int(id))
	if t.Suffix != "" {
		name += "-" + t.Suffix
	}
	flags := os.O_CREATE | os.O_WRONLY | os.O_TRUNC
	if t.Append {
		flags = os.O_CREATE | os.O_WRONLY | os.O_APPEND
	}
	file, err := os.OpenFile(filepath.Join(dir, name+".csv"), flags, 0644)
	if err != nil {
		return err
	}
	err = csv.NewWriter(file).WriteAll(append([][]string{t.Header}, t.Rows...))
	return errors.Join(err, file.Close())
}

// itoa formats a signed integer for a CSV cell.
func itoa[T ~int8 | ~int16 | ~int32 | ~int64](v T) string { return strconv.FormatInt(int64(v), 10) }

// utoa formats an unsigned integer for a CSV cell.
func utoa[T ~uint8 | ~uint16 | ~uint32 | ~uint64](v T) string {
	return strconv.FormatUint(uint64(v), 10)
}

// optional formats v, or an empty cell if the value does not exist (ok = false).
func optional(ok bool, v int64) string {
	if !ok {
		return ""
	}
	return itoa(v)
}
