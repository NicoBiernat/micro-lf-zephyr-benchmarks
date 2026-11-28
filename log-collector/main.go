package main

// This program collects the log output that the devices send over UDP (Zephyr's network log backend) and
// appends it to one file per device: <dir>/<source IP>.log. It replaces network_logs.sh, which did the same
// with socat:
//
//	socat -u UDP4-LISTEN:59072,reuseaddr,fork SYSTEM:'cat >> ./logs/${SOCAT_PEERADDR}.log'
//
// socat forks a child (plus sh and cat) per source address and port, and these children never exit, because
// UDP has no end of a connection. With 119 devices that reboot between runs, they pile up until fork() fails
// with EAGAIN at the process limit, and the logs are lost. This program is a single process instead: one
// goroutine receives all datagrams and hands them to one writer goroutine per source IP (not per port, so a
// rebooted device keeps its writer). A writer closes its file after -idle without data and opens it again on
// the next datagram, so the log files can be deleted or moved between runs.
//
// Usage:
//
//	log-collector [-listen :59072] [-dir ./logs] [-idle 10s] [-rcvbuf 4194304]
//
// Build a static binary (no cgo), e.g. for the lighthouse host:
//
//	CGO_ENABLED=0 go build -trimpath -ldflags '-s -w' -o log-collector .

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/netip"
	"os"
	"os/signal"
	"path/filepath"
	"sync"
	"syscall"
	"time"
)

const (
	// Largest UDP payload, so that no datagram is truncated.
	maxDatagramSize = 65535
	// Datagrams buffered per writer before the receiver blocks on it.
	writerQueueLen = 1024
)

func main() {
	listen := flag.String("listen", ":59072", "UDP address to receive the logs on (host:port)")
	dir := flag.String("dir", "./logs", "directory of the log files (<dir>/<source IP>.log)")
	idle := flag.Duration("idle", 10*time.Second, "close a log file after this time without data (it is opened again on the next datagram)")
	rcvbuf := flag.Int("rcvbuf", 4<<20, "socket receive buffer in bytes (capped by net.core.rmem_max)")
	flag.Parse()

	log.SetFlags(log.LstdFlags)

	if err := os.MkdirAll(*dir, 0o755); err != nil {
		log.Fatalf("creating log directory: %v", err)
	}

	addr, err := net.ResolveUDPAddr("udp", *listen)
	if err != nil {
		log.Fatalf("resolving %q: %v", *listen, err)
	}
	conn, err := net.ListenUDP("udp", addr)
	if err != nil {
		log.Fatalf("listening on %q: %v", *listen, err)
	}
	if err := conn.SetReadBuffer(*rcvbuf); err != nil {
		log.Printf("setting receive buffer to %d bytes: %v", *rcvbuf, err)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	log.Printf("receiving logs on %s, writing to %s", conn.LocalAddr(), *dir)
	if err := run(ctx, conn, *dir, *idle); err != nil {
		log.Fatal(err)
	}
	log.Printf("stopped")
}

// run receives datagrams on conn until ctx is done (then conn is closed) and appends each datagram to
// <dir>/<source IP>.log. It returns after all writers have written their queued datagrams.
func run(ctx context.Context, conn *net.UDPConn, dir string, idle time.Duration) error {
	go func() {
		<-ctx.Done()
		_ = conn.Close()
	}()

	var wg sync.WaitGroup
	writers := make(map[netip.Addr]chan []byte)
	defer func() {
		for _, ch := range writers {
			close(ch)
		}
		wg.Wait()
	}()

	buf := make([]byte, maxDatagramSize)
	for {
		n, src, err := conn.ReadFromUDPAddrPort(buf)
		if err != nil {
			if ctx.Err() != nil || errors.Is(err, net.ErrClosed) {
				return nil
			}
			// Temporary errors (e.g. ICMP-related) must not stop the collector.
			log.Printf("receiving: %v", err)
			continue
		}
		if n == 0 {
			continue
		}

		ip := src.Addr().Unmap()
		ch, ok := writers[ip]
		if !ok {
			ch = make(chan []byte, writerQueueLen)
			writers[ip] = ch
			path := filepath.Join(dir, ip.String()+".log")
			log.Printf("new device %s -> %s", ip, path)
			wg.Add(1)
			go func() {
				defer wg.Done()
				writeLog(path, ch, idle)
			}()
		}

		data := make([]byte, n)
		copy(data, buf[:n])
		ch <- data
	}
}

// writeLog appends every datagram from ch to the file at path, until ch is closed. The file is opened on
// demand and closed after idle without data, or after a failed write (it is opened again on the next datagram).
func writeLog(path string, ch <-chan []byte, idle time.Duration) {
	var f *os.File
	timer := time.NewTimer(idle)
	timer.Stop()
	closeFile := func() {
		if f != nil {
			if err := f.Close(); err != nil {
				log.Printf("closing %s: %v", path, err)
			}
			f = nil
		}
	}
	defer closeFile()

	failing := false // log only the first of consecutive errors
	for {
		var idleC <-chan time.Time
		if f != nil {
			idleC = timer.C
		}

		select {
		case data, ok := <-ch:
			if !ok {
				return
			}
			if f == nil {
				var err error
				f, err = os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o644)
				if err != nil {
					if !failing {
						log.Printf("opening %s: %v (dropping data until it can be opened)", path, err)
						failing = true
					}
					f = nil
					continue
				}
			}
			if _, err := f.Write(data); err != nil {
				if !failing {
					log.Printf("writing %s: %v", path, err)
					failing = true
				}
				closeFile()
				continue
			}
			if failing {
				log.Printf("writing %s again", path)
				failing = false
			}
			timer.Reset(idle)
		case <-idleC:
			closeFile()
		}
	}
}

func init() {
	flag.Usage = func() {
		fmt.Fprintf(flag.CommandLine.Output(), "Usage: %s [flags]\n\nAppends the UDP log output of every device to <dir>/<source IP>.log.\n\n", os.Args[0])
		flag.PrintDefaults()
	}
}
