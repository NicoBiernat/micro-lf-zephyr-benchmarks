package records

import (
	"encoding/binary"
	"fmt"
)

// decodeAll decodes raw as consecutive values of the fixed-size type T.
func decodeAll[T any](raw []byte, what string) ([]T, error) {
	size := binary.Size(*new(T))
	if len(raw)%size != 0 {
		return nil, fmt.Errorf("%s: %d bytes, not a multiple of %d", what, len(raw), size)
	}
	values := make([]T, len(raw)/size)
	if _, err := binary.Decode(raw, binary.LittleEndian, values); err != nil {
		return nil, fmt.Errorf("%s: %w", what, err)
	}
	return values, nil
}

// DecodeRecord decodes a record of the fixed-size type T, nil if the node did not send it (raw is nil).
func DecodeRecord[T any](raw []byte, what string) (*T, error) {
	if raw == nil {
		return nil, nil
	}
	var record T
	if size := binary.Size(record); len(raw) != size {
		return nil, fmt.Errorf("%s has %d bytes, expected %d", what, len(raw), size)
	}
	if _, err := binary.Decode(raw, binary.LittleEndian, &record); err != nil {
		return nil, fmt.Errorf("%s: %w", what, err)
	}
	return &record, nil
}

// Counted holds values of which a device counts all (Total), but stores only a limited number.
type Counted[T any] struct {
	Total  int64
	Stored []T
}

// DecodeCounted decodes the stored values, nil if the node sent neither a total (-1) nor values.
func DecodeCounted[T any](total int64, raw []byte, what, unit string) (*Counted[T], error) {
	if total < 0 {
		if len(raw) > 0 {
			return nil, fmt.Errorf("received %d bytes of %s without the number of %s", len(raw), what, unit)
		}
		return nil, nil
	}
	stored, err := decodeAll[T](raw, what)
	if err != nil {
		return nil, err
	}
	if int64(len(stored)) > total {
		return nil, fmt.Errorf("received %d %s but only %d %s", len(stored), what, total, unit)
	}
	return &Counted[T]{Total: total, Stored: stored}, nil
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
