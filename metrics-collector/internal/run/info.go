package run

import (
	"encoding/json"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// ResultsDir is the directory the results of a run are written to: <base>/<name>, or <base>/<start time> without a
// name.
func ResultsDir(base, name string, started time.Time) string {
	if name == "" {
		name = started.Format(time.RFC3339)
	}
	return filepath.Join(base, name)
}

// Params collects the repeated -param key=value flags (a flag.Value).
type Params map[string]string

func (p Params) String() string { return fmt.Sprint(map[string]string(p)) }

func (p Params) Set(kv string) error {
	k, v, ok := strings.Cut(kv, "=")
	if !ok || k == "" {
		return fmt.Errorf("expected key=value, got %q", kv)
	}
	p[k] = v
	return nil
}

// WriteInfo writes <dir>/run.json with the benchmark parameters (numbers as numbers), so that the analysis knows
// what was measured: build.json if there is a build, otherwise the benchmark is the part of the name before the
// first '-'.
func WriteInfo(dir string, build *Build, name string, started time.Time, p Params) error {
	info := map[string]any{}
	if build != nil {
		maps.Copy(info, build.Raw)
		info["build_dir"] = build.Path
		info["benchmark"] = build.Raw["program"]
	} else if name != "" {
		info["benchmark"], _, _ = strings.Cut(name, "-")
	}
	info["started"] = started.Format(time.RFC3339)
	for k, v := range p {
		if n, err := strconv.ParseFloat(v, 64); err == nil {
			info[k] = n
		} else {
			info[k] = v
		}
	}
	if err := os.MkdirAll(dir, 0755); err != nil {
		return err
	}
	data, err := json.MarshalIndent(info, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(dir, "run.json"), append(data, '\n'), 0644)
}
