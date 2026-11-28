package records

import "fmt"

// Measurements are the measurements of one federate, all in nanoseconds. They are written to <id>.csv with the
// lag, which is not sent but computed here: lag = physical - logical (signed: may be negative with clock sync).
type Measurements struct {
	Logical  []int64
	Physical []int64
	Latency  []int64
}

// DecodeMeasurements decodes the measurement fields (logical, physical, latency) with count values each.
func DecodeMeasurements(logical, physical, latency []byte, count int) (*Measurements, error) {
	var values [3][]int64
	for f, raw := range [][]byte{logical, physical, latency} {
		if len(raw) != count*8 {
			return nil, fmt.Errorf("field %d has %d bytes, expected %d", f, len(raw), count*8)
		}
		var err error
		if values[f], err = decodeAll[int64](raw, fmt.Sprintf("field %d", f)); err != nil {
			return nil, err
		}
	}
	return &Measurements{Logical: values[0], Physical: values[1], Latency: values[2]}, nil
}

// Table is <id>.csv. It is appended to, so an upload never overwrites an earlier one of the same node.
func (m *Measurements) Table() Table {
	t := Table{Header: []string{"logical", "physical", "latency", "lag"}, Append: true}
	for i := range m.Logical {
		t.Rows = append(t.Rows, []string{itoa(m.Logical[i]), itoa(m.Physical[i]), itoa(m.Latency[i]),
			itoa(m.Physical[i] - m.Logical[i])})
	}
	return t
}

// TardyTable is <id>-tardy.csv with the tardy inputs (STP violations) of a federate: one row per stored tardiness
// value (logical time - intended time of a late input in ns, see new_tardy in benchmark.c) with the total number of
// tardy inputs in every row (a single row with an empty tardiness if no value is stored).
func TardyTable(t *Counted[int64]) Table {
	return countedTable(t, "tardy", []string{"tardy_count", "tardiness"},
		func(v int64) []string { return []string{itoa(v)} })
}
