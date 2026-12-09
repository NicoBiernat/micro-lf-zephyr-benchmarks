// Package fixtures provides records as the devices send them, their expected CSV files and encoders for the tests
// of the other packages.
package fixtures

import (
	"bytes"
	"encoding/binary"
	"math"

	"google.golang.org/protobuf/proto"

	"metrics-collector/internal/pb"
	"metrics-collector/internal/records"
)

// Never is NEVER of reactor-uc (math.MinInt64), e.g. a milestone that was not reached.
const Never = math.MinInt64

/* Encoding like the devices -------------------------------------------------------------------------- */

func U32(v uint32) []byte { return binary.LittleEndian.AppendUint32(nil, v) }

func I64s(values ...int64) []byte {
	var raw []byte
	for _, v := range values {
		raw = binary.LittleEndian.AppendUint64(raw, uint64(v))
	}
	return raw
}

// Encode encodes a record (or a slice of records) like the devices: little-endian, without padding.
func Encode(record any) []byte {
	raw, err := binary.Append(nil, binary.LittleEndian, record)
	if err != nil {
		panic(err)
	}
	return raw
}

func Concat(parts ...[]byte) []byte { return bytes.Join(parts, nil) }

/* Records and their CSV files ------------------------------------------------------------------------ */

// Startup: boot_hw = 2 s, startup_hw = 12 s, startup_physical = 1000.0005 s, start_time = 1000 s
// => boot_synced = 990.0005 s, boot_to_start = 9.9995 s, startup_lag = 0.5 ms
var Startup = records.Startup{BootHW: 2_000_000_000, StartupHW: 12_000_000_000, StartupPhysical: 1_000_000_500_000,
	StartTime: 1_000_000_000_000}

const StartupCSV = "boot_hw,startup_hw,startup_physical,start_time,boot_synced,boot_to_start,startup_lag\n" +
	"2000000000,12000000000,1000000500000,1000000000000,990000500000,9999500000,500000\n"

// Shutdown: shutdown_hw = 70 s, shutdown_physical = 1060.002 s, shutdown tag = (1060 s, 1), request at
// (1059.9 s, 0) at physical 1059.9001 s => shutdown_lag = 2 ms, request_to_shutdown = 101.9 ms
var Shutdown = records.Shutdown{ShutdownHW: 70_000_000_000, ShutdownPhysical: 1_060_002_000_000,
	ShutdownTime: 1_060_000_000_000, ShutdownMicrostep: 1, RequestPhysical: 1_059_900_100_000,
	RequestTime: 1_059_900_000_000, RequestMicrostep: 0}

const ShutdownHeader = "shutdown_hw,shutdown_physical,shutdown_time,shutdown_microstep,request_physical," +
	"request_time,request_microstep,shutdown_lag,request_to_shutdown\n"

const ShutdownCSV = ShutdownHeader +
	"70000000000,1060002000000,1060000000000,1,1059900100000,1059900000000,0,2000000,101900000\n"

// ClockSyncRounds: two adjusted rounds and one discarded round of 5 in total; the error bound is |offset| + rtt/2.
var ClockSyncRounds = []records.ClockSyncRound{
	{HWTime: 1_000_000_000, SyncedTime: 1_000_000_000_000, Offset: -30_000, RTT: 200_000, Correction: -1500, Seq: 1,
		Result: 0, Priority: 1, MasterIndex: 0},
	{HWTime: 2_000_000_000, SyncedTime: 1_001_000_010_000, Offset: 4_000, RTT: 180_000, Correction: 250, Seq: 2,
		Result: 0, Priority: 1, MasterIndex: 0},
	{HWTime: 3_000_000_000, SyncedTime: 1_002_000_011_000, Offset: 0, RTT: -1, Correction: 0, Seq: 3,
		Result: 3, Priority: 2, MasterIndex: 1},
}

const ClockSyncHeader = "rounds_total,seq,result,priority,master_index,hw_time,synced_time,offset,rtt," +
	"correction_ppb,error_bound\n"

const ClockSyncCSV = ClockSyncHeader +
	"5,1,adjusted,1,0,1000000000,1000000000000,-30000,200000,-1500,130000\n" +
	"5,2,adjusted,1,0,2000000000,1001000010000,4000,180000,250,94000\n" +
	"5,3,discarded,2,1,3000000000,1002000011000,0,-1,0,-1\n"

// Runtime: event i counts i, the first milestone is 1000, the others NEVER, cycles_all 900, group i has 10*i cycles
// and 100*i stack bytes, CoAP counter i is 20+i, net counter i is 30+i.
func Runtime() records.Runtime {
	var r records.Runtime
	r.Version, r.NumEvents, r.CyclesAll = records.RuntimeVersion, uint32(len(r.Events)), 900
	r.Milestones = [3]int64{1000, Never, Never}
	for i := range r.Events {
		r.Events[i] = uint32(i)
	}
	for i := range r.Cycles {
		r.Cycles[i], r.StackUsed[i] = uint64(10*i), uint32(100*i)
	}
	for i := range r.Coap {
		r.Coap[i] = uint32(20 + i)
	}
	for i := range r.Net {
		r.Net[i] = uint32(30 + i)
	}
	return r
}

const RuntimeCSV = "version," +
	"ev_fed_input_buffer_full,ev_fed_input_past_tag_dropped,ev_fed_input_after_stop_tag,ev_fed_input_dropped_other," +
	"ev_fed_output_not_connected,ev_event_dropped,ev_clock_sync_msg_dropped,ev_clock_sync_out_of_order," +
	"ev_coordination_msg_dropped,ev_startup_connected,ev_startup_handshake_completed," +
	"ev_startup_negotiation_completed,connected_hw,handshake_hw,negotiated_hw,cycles_all," +
	"cycles_main,cycles_idle,cycles_logging,cycles_net_rx,cycles_net_tx,cycles_eth,cycles_coap_server," +
	"cycles_coap_client,cycles_other,stack_main,stack_idle,stack_logging,stack_net_rx,stack_net_tx,stack_eth," +
	"stack_coap_server,stack_coap_client,stack_other,coap_sent_con,coap_sent_non,coap_retransmissions,coap_acked," +
	"coap_failed,coap_dropped,coap_rx_con,coap_rx_non,coap_rx_dup,coap_connect_failed,net_ipv4_recv,net_ipv4_drop," +
	"net_udp_recv,net_udp_drop,net_tcp_recv,net_tcp_drop,net_processing_error\n" +
	"1,0,1,2,3,4,5,6,7,8,9,10,11,1000,,,900,0,10,20,30,40,50,60,70,80," +
	"0,100,200,300,400,500,600,700,800,20,21,22,23,24,25,26,27,28,29,30,31,32,33,34,35,36\n"

/* Protobuf uploads ----------------------------------------------------------------------------------- */

// Upload is an upload (package upload) with build id buildID, the given measurements (logical, physical, latency
// per row), 5 clock-sync rounds of which ClockSyncRounds are stored, and the startup, shutdown and runtime records
// above.
func Upload(buildID uint32, measurements ...[3]int64) *pb.Upload {
	u := &pb.Upload{BuildId: buildID, ClockSyncTotal: 5}
	for _, m := range measurements {
		u.Logical, u.Physical, u.Latency = append(u.Logical, m[0]), append(u.Physical, m[1]), append(u.Latency, m[2])
	}
	for _, r := range ClockSyncRounds {
		u.ClockSync = append(u.ClockSync, &pb.ClockSyncRound{HwTime: r.HWTime, SyncedTime: r.SyncedTime,
			Offset: r.Offset, Rtt: r.RTT, Correction: r.Correction, SequenceNumber: r.Seq, Result: uint32(r.Result),
			Priority: uint32(r.Priority), MasterIndex: int32(r.MasterIndex)})
	}
	u.Startup = &pb.Startup{BootHw: Startup.BootHW, StartupHw: Startup.StartupHW,
		StartupPhysical: Startup.StartupPhysical, StartTime: Startup.StartTime}
	u.Shutdown = &pb.Shutdown{ShutdownHw: Shutdown.ShutdownHW, ShutdownPhysical: Shutdown.ShutdownPhysical,
		ShutdownTime: Shutdown.ShutdownTime, ShutdownMicrostep: uint32(Shutdown.ShutdownMicrostep),
		Request: &pb.ShutdownRequest{Physical: Shutdown.RequestPhysical, Time: Shutdown.RequestTime,
			Microstep: uint32(Shutdown.RequestMicrostep)}}
	r := Runtime()
	u.Runtime = &pb.Runtime{Events: r.Events[:], Milestones: r.Milestones[:], CyclesAll: r.CyclesAll,
		Cycles: r.Cycles[:], StackUsed: r.StackUsed[:], Coap: r.Coap[:], Net: r.Net[:]}
	return u
}

// Marshal encodes an upload like the devices.
func Marshal(u *pb.Upload) []byte {
	data, err := proto.Marshal(u)
	if err != nil {
		panic(err)
	}
	return data
}
