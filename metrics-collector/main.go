// Command metrics-collector collects Lingua Franca benchmark measurements from embedded devices, which store the
// measurements in memory and upload them when the benchmark is done. The node id is the last byte of the source IP.
//
// A node uploads one encoded message (lfbench.Upload, proto/benchmark.proto of the template); the transports only
// carry its bytes. The packages in internal/:
//
//	coap, tcp   the two transports, both active at the same time: CoAP (UDP port 5690, POST /upload, block-wise) and
//	            TCP (port 1235, length-delimited). Firmware built before 2026-12-12 uploads via CoAP to port 5683, the
//	            port of the LF CoAP channel; the collector listens there too, unless the build has a federate on this
//	            host with a CoAP channel (native_federates with channel=coap), whose channel needs that port.
//	upload      decodes an upload (protobuf, generated code in pb), the same for both transports
//	collector   the uploads of all nodes of the run: build check and saving
//	records     the records of an upload and their CSV files (<id>.csv, <id>-tardy.csv, <id>-clocksync.csv,
//	            <id>-startup.csv, <id>-shutdown.csv, <id>-runtime.csv)
//	run         build.json, run.json and the results directory
//
// Run it once per benchmark run, on the build directory that the devices were updated from (see
// lf-zephyr-uc-template/build_benchmark.sh):
//
//	metrics-collector -build ../builds/Star-n_receivers=118-after=10ms -results ../results
//
// The name, parameters and federates are read from build.json in that directory. The results are written to
// results/<name> together with run.json (build.json plus the start time), which the analysis
// (lf-zephyr-uc-template/analysis/analyze.py) reads. Uploads with another build id than build.json are rejected,
// so results never mix with firmware from another build, and the collector reports which federates are missing.
//
// Without -build (firmware built with build.sh), the name and parameters can be given by hand:
//
//	metrics-collector -name Star-n118-after10ms -param n=118 -param channel=coap -param after_ms=10
//
// Without -build and -name, results/<start time> is used. -results sets the base directory instead of results
// (relative to the working directory), e.g. -results ../results.
package main

import (
	"flag"
	"fmt"
	"log"
	"net"
	"os"
	"strings"
	"time"

	coapNet "github.com/plgd-dev/go-coap/v3/net"

	"metrics-collector/internal/coap"
	"metrics-collector/internal/collector"
	"metrics-collector/internal/run"
	"metrics-collector/internal/tcp"
)

const (
	coapListenAddr = "192.168.0.1:5690"
	// Upload port of firmware built before 2026-12-12 (the CoAP default port, which the LF CoAP channel uses too)
	legacyCoapListenAddr = "192.168.0.1:5683"
	tcpListenAddr        = "192.168.0.1:1235"
)

func main() {
	p := run.Params{}
	buildDir := flag.String("build", "", "build directory of build_benchmark.sh (with build.json): name, parameters "+
		"and federates of the run; uploads from other firmware are rejected")
	name := flag.String("name", "", "name of the results directory, e.g. Star-n118-after10ms (default: the start "+
		"time); the part before the first '-' is stored as the benchmark")
	base := flag.String("results", "results",
		"base directory of the results; each run is written to <results>/<name> or <results>/<start time>")
	flag.Var(p, "param", "benchmark parameter key=value for run.json, repeatable, "+
		"e.g. -param n=118 -param channel=coap -param after_ms=10 -param maxwait_ms=forever")
	flag.Parse()

	var build *run.Build
	if *buildDir != "" {
		var err error
		if build, err = run.ReadBuild(strings.TrimRight(*buildDir, "/")); err != nil {
			log.Fatal(err)
		}
		if *name == "" {
			*name = build.Name
		}
		fmt.Printf("Build %s (id %d), %d federates\n", build.Name, build.ID, len(build.IDs))
	}
	started := time.Now()
	dir := run.ResultsDir(*base, *name, started)
	if _, err := os.Stat(dir); err == nil && *name != "" {
		// <id>.csv is appended to, so never mix two runs in one directory
		*name += "-" + started.Format(time.RFC3339)
		dir = run.ResultsDir(*base, *name, started)
		fmt.Println("Results directory exists already, using", dir)
	}

	l, err := net.Listen("tcp4", tcpListenAddr)
	if err != nil {
		log.Fatal(err)
	}
	udp, err := coapNet.NewListenUDP("udp4", coapListenAddr)
	if err != nil {
		log.Fatal(err)
	}
	var legacyUDP *coapNet.UDPConn
	if build == nil || !build.NativeCoAP {
		if legacyUDP, err = coapNet.NewListenUDP("udp4", legacyCoapListenAddr); err != nil {
			log.Fatal(err)
		}
	}
	if build != nil || *name != "" || len(p) > 0 {
		if err := run.WriteInfo(dir, build, *name, started, p); err != nil {
			log.Fatal(err)
		}
	}
	c := collector.New(dir, build)
	fmt.Println("Writing results to", dir)
	fmt.Println("Listening for TCP on", tcpListenAddr)
	go tcp.Serve(l, c)

	if legacyUDP != nil {
		fmt.Println("Listening for CoAP on", legacyCoapListenAddr, "(firmware before 2026-12-12)")
		go func() { log.Fatal(coap.NewServer(c).Serve(legacyUDP)) }()
	} else {
		fmt.Println("Not listening on", legacyCoapListenAddr+": the native federate's CoAP channel uses it")
	}
	fmt.Println("Listening for CoAP on", coapListenAddr)
	log.Fatal(coap.NewServer(c).Serve(udp))
}
