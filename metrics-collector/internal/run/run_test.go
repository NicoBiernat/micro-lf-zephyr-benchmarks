package run

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

func testBuild() *Build {
	return &Build{Path: "builds/Test", Name: "Test", ID: 42, IDs: map[uint8]string{1: "a", 2: "b"}}
}

func TestCheck(t *testing.T) {
	var none *Build
	if err := none.Check(7, 3); err != nil {
		t.Fatalf("without -build everything is accepted, got %v", err)
	}
	b := testBuild()
	for _, c := range []struct {
		id      uint8
		buildID int64
		ok      bool
	}{{1, 42, true}, {2, 42, true}, {3, 42, false}, {1, 0, false}, {1, -1, false}} {
		if err := b.Check(c.id, c.buildID); (err == nil) != c.ok {
			t.Errorf("Check(%d, %d) = %v, want ok = %v", c.id, c.buildID, err, c.ok)
		}
	}
}

func TestMissing(t *testing.T) {
	b := testBuild()
	if got := b.Missing(map[uint8]bool{}); !slices.Equal(got, []string{"1 (a)", "2 (b)"}) {
		t.Errorf("none saved: %v", got)
	}
	if got := b.Missing(map[uint8]bool{1: true, 2: true}); len(got) != 0 {
		t.Errorf("all saved: %v", got)
	}
}

func TestReadBuildAndWriteInfo(t *testing.T) {
	dir := t.TempDir()
	os.WriteFile(filepath.Join(dir, "build.json"), []byte(`{"name": "Star-n_receivers=2", "program": "Star",
		"build_id": 7, "params": {"n_receivers": 2},
		"federates": [{"id": 13, "federate": "sender"}, {"id": 14, "federate": "receivers_0"}]}`), 0644)
	b, err := ReadBuild(dir)
	if err != nil {
		t.Fatal(err)
	}
	if b.Name != "Star-n_receivers=2" || b.ID != 7 || b.IDs[14] != "receivers_0" || len(b.IDs) != 2 {
		t.Fatalf("unexpected build %+v", b)
	}
	started := time.Date(2026, 1, 4, 0, 0, 0, 0, time.UTC)
	if err := WriteInfo(filepath.Join(dir, "out"), b, b.Name, started, Params{"label": "dry run"}); err != nil {
		t.Fatal(err)
	}
	data, _ := os.ReadFile(filepath.Join(dir, "out", "run.json"))
	for _, want := range []string{`"benchmark": "Star"`, `"n_receivers": 2`, `"label": "dry run"`, `"started"`,
		`"federates"`, `"build_dir"`} {
		if !strings.Contains(string(data), want) {
			t.Errorf("run.json misses %s:\n%s", want, data)
		}
	}

	os.WriteFile(filepath.Join(dir, "build.json"), []byte(`{"name": "x", "program": "Star"}`), 0644)
	if _, err := ReadBuild(dir); err == nil {
		t.Fatal("expected an error for build.json without build id and federates")
	}
}

func TestWriteInfoWithoutBuild(t *testing.T) {
	dir := t.TempDir()
	p := Params{}
	for _, kv := range []string{"n=118", "maxwait_ms=forever"} {
		if err := p.Set(kv); err != nil {
			t.Fatal(err)
		}
	}
	if err := p.Set("novalue"); err == nil {
		t.Error("-param without '=' accepted")
	}
	if err := WriteInfo(dir, nil, "Star-n118", time.Now(), p); err != nil {
		t.Fatal(err)
	}
	data, _ := os.ReadFile(filepath.Join(dir, "run.json"))
	for _, want := range []string{`"benchmark": "Star"`, `"n": 118`, `"maxwait_ms": "forever"`} {
		if !strings.Contains(string(data), want) {
			t.Errorf("run.json misses %s:\n%s", want, data)
		}
	}
}

func TestResultsDir(t *testing.T) {
	started := time.Date(2026, 11, 20, 17, 0, 0, 0, time.UTC)
	if got := ResultsDir("results", "", started); got != "results/2026-11-20T17:00:00Z" {
		t.Errorf("default: %s", got)
	}
	if got := ResultsDir("../results/", "Star-n_receivers=2", started); got != "../results/Star-n_receivers=2" {
		t.Errorf("with -results and -name: %s", got)
	}
}
