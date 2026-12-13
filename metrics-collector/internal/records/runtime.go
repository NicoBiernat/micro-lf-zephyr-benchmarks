package records

import "math"

// Names of the entries of the arrays of Runtime, in the order of the firmware.
var (
	// RuntimeEvent in reactor-uc's runtime_observer.h.
	runtimeEventNames = [...]string{"fed_input_buffer_full", "fed_input_past_tag_dropped", "fed_input_after_stop_tag",
		"fed_input_dropped_other", "fed_output_not_connected", "event_dropped", "clock_sync_msg_dropped",
		"clock_sync_out_of_order", "coordination_msg_dropped", "startup_connected", "startup_handshake_completed",
		"startup_negotiation_completed"}
	// Startup milestones (raw platform time, same clock as boot_hw in the startup record).
	runtimeMilestoneNames = [...]string{"connected_hw", "handshake_hw", "negotiated_hw"}
	// Thread groups of benchmark.c (THREAD_GROUP_*).
	runtimeThreadGroups = [...]string{"main", "idle", "logging", "net_rx", "net_tx", "eth", "coap_server",
		"coap_client", "other"}
	// CoapUdpIpChannelTotalStats in reactor-uc's coap_udp_ip_channel.h.
	runtimeCoapNames = [...]string{"sent_con", "sent_non", "retransmissions", "acked", "failed", "dropped", "rx_con",
		"rx_non", "rx_dup", "connect_failed", "sent_non_tagged", "rx_non_tagged"}
	// Zephyr network statistics.
	runtimeNetNames = [...]string{"ipv4_recv", "ipv4_drop", "udp_recv", "udp_drop", "tcp_recv", "tcp_drop",
		"processing_error"}
)

// runtimeVersion is the first column of <id>-runtime.csv (the layout of the record): 1 since the first one, 2 since
// coap_sent_non_tagged and coap_rx_non_tagged (@lossy messages; 0 in records of firmware without them).
const runtimeVersion = "2"

// Runtime is the runtime record of a federate (lfbench.Runtime): the counts of the
// reactor-uc RuntimeEvents (dropped messages and events, startup milestones), the raw platform time of the startup
// milestones, the CPU cycles per thread group between startup and shutdown, the stack high-water mark per thread
// group, the totals of all CoAP channels and Zephyr's network statistics.
type Runtime struct {
	Events     [len(runtimeEventNames)]uint32
	Milestones [len(runtimeMilestoneNames)]int64 // math.MinInt64 (NEVER) if not reached
	CyclesAll  uint64                            // CPU cycles between startup and shutdown (idle included)
	Cycles     [len(runtimeThreadGroups)]uint64
	StackUsed  [len(runtimeThreadGroups)]uint32
	Coap       [len(runtimeCoapNames)]uint32
	Net        [len(runtimeNetNames)]uint32
}

// Table is <id>-runtime.csv: one row, the milestone columns are empty if the milestone was not reached.
func (r *Runtime) Table() Table {
	t := Table{Suffix: "runtime", Header: []string{"version"}, Rows: [][]string{{runtimeVersion}}}
	add := func(column, value string) {
		t.Header = append(t.Header, column)
		t.Rows[0] = append(t.Rows[0], value)
	}
	for i, name := range runtimeEventNames {
		add("ev_"+name, utoa(r.Events[i]))
	}
	for i, name := range runtimeMilestoneNames {
		add(name, optional(r.Milestones[i] != math.MinInt64, r.Milestones[i]))
	}
	add("cycles_all", utoa(r.CyclesAll))
	for i, group := range runtimeThreadGroups {
		add("cycles_"+group, utoa(r.Cycles[i]))
	}
	for i, group := range runtimeThreadGroups {
		add("stack_"+group, utoa(r.StackUsed[i]))
	}
	for i, name := range runtimeCoapNames {
		add("coap_"+name, utoa(r.Coap[i]))
	}
	for i, name := range runtimeNetNames {
		add("net_"+name, utoa(r.Net[i]))
	}
	return t
}
