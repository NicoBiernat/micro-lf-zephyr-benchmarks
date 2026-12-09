package records

// Counted holds values of which a device counts all (Total), but stores only a limited number.
type Counted[T any] struct {
	Total  int64
	Stored []T
}

// countedTable is the CSV file of counted values: one row per stored value (row(v)) with the total in the first
// column, or a single row with the total and empty cells (one per remaining header column) if none is stored.
func countedTable[T any](c *Counted[T], suffix string, header []string, row func(T) []string) Table {
	total := itoa(c.Total)
	t := Table{Suffix: suffix, Header: header}
	if len(c.Stored) == 0 {
		t.Rows = [][]string{append([]string{total}, make([]string, len(header)-1)...)}
	}
	for _, v := range c.Stored {
		t.Rows = append(t.Rows, append([]string{total}, row(v)...))
	}
	return t
}
