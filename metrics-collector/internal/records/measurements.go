package records

// Measurements are the measurements of one federate, all in nanoseconds, the same number of each. They are written
// to <id>.csv with the lag, which is not sent but computed here: lag = physical - logical (signed: may be negative
// with clock sync). Tardy flags the measurements whose input was tardy (0/1 in the column tardy); firmware before
// 2026-12-10 sends no flags, then the column is left out.
type Measurements struct {
	Logical  []int64
	Physical []int64
	Latency  []int64
	Tardy    []bool
}

// Table is <id>.csv. It is appended to, so an upload never overwrites an earlier one of the same node.
func (m *Measurements) Table() Table {
	t := Table{Header: []string{"logical", "physical", "latency", "lag"}, Append: true}
	flags := m.Tardy != nil
	if flags {
		t.Header = append(t.Header, "tardy")
	}
	for i := range m.Logical {
		row := []string{itoa(m.Logical[i]), itoa(m.Physical[i]), itoa(m.Latency[i]), itoa(m.Physical[i] - m.Logical[i])}
		if flags {
			row = append(row, map[bool]string{false: "0", true: "1"}[m.Tardy[i]])
		}
		t.Rows = append(t.Rows, row)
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
