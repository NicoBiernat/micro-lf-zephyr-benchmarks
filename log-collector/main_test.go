package main

import (
	"context"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestRunAppendsPerSourceIP(t *testing.T) {
	dir := t.TempDir()
	// Pre-existing content must be kept (append, like cat >>).
	if err := os.WriteFile(filepath.Join(dir, "127.0.0.1.log"), []byte("old\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	conn, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error)
	go func() { done <- run(ctx, conn, dir, 50*time.Millisecond) }()

	send := func(src net.IP, msg string) {
		c, err := net.DialUDP("udp", &net.UDPAddr{IP: src}, conn.LocalAddr().(*net.UDPAddr))
		if err != nil {
			t.Fatal(err)
		}
		defer c.Close()
		if _, err := c.Write([]byte(msg)); err != nil {
			t.Fatal(err)
		}
	}

	// Two source ports of the same IP (e.g. a rebooted device) end up in the same file.
	send(net.IPv4(127, 0, 0, 1), "a\n")
	send(net.IPv4(127, 0, 0, 1), "b\n")
	send(net.IPv4(127, 0, 0, 2), "c\n")

	// After the idle timeout the file is closed, so it can be removed and is created again.
	time.Sleep(200 * time.Millisecond)
	if err := os.Remove(filepath.Join(dir, "127.0.0.2.log")); err != nil {
		t.Fatal(err)
	}
	send(net.IPv4(127, 0, 0, 2), "d\n")
	time.Sleep(100 * time.Millisecond)

	cancel()
	if err := <-done; err != nil {
		t.Fatal(err)
	}

	for name, want := range map[string]string{"127.0.0.1.log": "old\na\nb\n", "127.0.0.2.log": "d\n"} {
		got, err := os.ReadFile(filepath.Join(dir, name))
		if err != nil {
			t.Fatal(err)
		}
		if string(got) != want {
			t.Errorf("%s = %q, want %q", name, got, want)
		}
	}
}
