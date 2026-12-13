"""The runtime record of a federate (<id>-runtime.csv, see RuntimeRecord in benchmark.c): what the log shows during
the dry runs, also for runs with logging off.

- events: how often reactor-uc reported each RuntimeEvent (lf_runtime_event_observed): dropped federated inputs and
  outputs, dropped local events, dropped or out-of-order clock-sync messages, dropped coordination messages, and the
  startup milestones (once each)
- milestones: raw platform time of the startup milestones (connected to all neighbors, handshake completed, start
  time negotiated), the same clock as boot_hw of the startup record
- CPU cycles per thread group between the startup and the shutdown reaction, and the stack high-water mark per group
- the totals of all CoAP channels (CoapUdpIpChannel_get_total_stats) and Zephyr's network statistics

Federates on a Linux host (platform "native" in build.json, benchmark_posix.c) only record the events and milestones:
their CPU, stack, CoAP and network columns are <NA> here (the record has 0), never 0 %. Their boot_hw is the start of
the process, so their milestones are ms since the process start.
"""

import pandas as pd

# Events that lose a message or an event. A message for a tag after the stop tag is not lost: the federation stops
# before that tag (it can be in flight at a coordinated shutdown), so it is not counted.
DROP_EVENTS = ["fed_input_buffer_full", "fed_input_past_tag_dropped", "fed_input_dropped_other",
               "fed_output_not_connected", "event_dropped", "clock_sync_msg_dropped", "coordination_msg_dropped"]
OTHER_EVENTS = ["fed_input_after_stop_tag", "clock_sync_out_of_order"]
MILESTONES = {"connected_hw": "connected_ms", "handshake_hw": "handshake_ms", "negotiated_hw": "negotiated_ms"}
THREAD_GROUPS = ["main", "idle", "logging", "net_rx", "net_tx", "eth", "coap_server", "coap_client", "other"]
# sent_non_tagged / rx_non_tagged: the @lossy messages among sent_non / rx_non (runtime records of version 2). Their
# sums over all federates differ by the number of lost @lossy messages.
COAP_COUNTERS = ["sent_con", "sent_non", "retransmissions", "acked", "failed", "dropped", "rx_con", "rx_non", "rx_dup",
                 "connect_failed", "sent_non_tagged", "rx_non_tagged"]
NET_DROPS = ["ipv4_drop", "udp_drop", "tcp_drop", "processing_error"]


def runtime_table(run):
    """Per federate with a runtime record: drops per kind and in total, startup milestones (ms since boot), CPU share
    (%) and stack use (bytes) per thread group, CoAP counters and network drops. Empty without runtime records."""
    r = run.runtime
    if r.empty:
        return pd.DataFrame(index=pd.Index([], name="id"))
    t = pd.DataFrame(index=r.index)
    for e in DROP_EVENTS + OTHER_EVENTS:
        t[f"ev_{e}"] = r[f"ev_{e}"]
    t["drops"] = sum(r[f"ev_{e}"] for e in DROP_EVENTS)
    boot = run.startup["boot_hw"].reindex(r.index) if "boot_hw" in run.startup else pd.Series(pd.NA, index=r.index)
    for hw, ms in MILESTONES.items():
        t[ms] = (r[hw] - boot).astype("Float64") / 1e6
    cycles = r["cycles_all"].astype("Float64").where(r["cycles_all"] > 0)
    for g in THREAD_GROUPS:
        t[f"cpu_{g}_pct"] = r[f"cycles_{g}"] / cycles * 100
        t[f"stack_{g}"] = r[f"stack_{g}"]
    for c in COAP_COUNTERS:
        # <NA> in runtime records of version 1, which have no @lossy counters
        t[f"coap_{c}"] = r[f"coap_{c}"] if f"coap_{c}" in r else pd.Series(pd.NA, index=r.index, dtype="Int64")
    t["net_drops"] = sum(r[f"net_{c}"] for c in NET_DROPS)
    native = [i for i in t.index if run.platforms.get(i) == "native"]
    if native:
        na_columns = [c for c in t.columns if c.startswith(("cpu_", "stack_", "coap_")) or c == "net_drops"]
        t[na_columns] = t[na_columns].astype("Float64")
        t.loc[native, na_columns] = pd.NA
    return t


def drop_details(table):
    """{event: total} of the drop events that happened."""
    totals = {e: int(table[f"ev_{e}"].sum()) for e in DROP_EVENTS}
    return {e: n for e, n in totals.items() if n}
