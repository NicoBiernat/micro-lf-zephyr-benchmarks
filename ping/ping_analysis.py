#!/usr/bin/env python3
"""Ping test of the Lighthouse network: pings every controller and plots the results with outliers.

Usage (venv with requirements.txt, see README.md):
  ping_analysis.py icmp [options] [FIRST_ID [LAST_ID]]   ICMP ping, write a CSV, then analyze it
  ping_analysis.py udp [options] [FIRST_ID [LAST_ID]]    linc UDP ping, write a CSV, then analyze it
  ping_analysis.py analyze CSV... [-o DIR]               analyze CSVs of an earlier ping

Two protocols, run separately, because they measure different layers of a controller:
  icmp  ICMP echo with the system ping (iputils). The W5500 answers it in hardware: network + Ethernet chip only.
  udp   application-level ping of linc (UDP port 80, command Ping = 0x02): request [0x02, id_hi, id_lo], response
        [0x02, id_hi, id_lo, 6 lamp errors, controller_id, lamps_present]. linc answers it in software after pinging
        its 6 lamps over SPI, so the RTT also contains linc's request loop and the lamp pings. Only controllers
        running linc answer (not linc-boot alone or an LF application).
Both use ping's semantics (ping -c COUNT -w DEADLINE -i INTERVAL): one request every INTERVAL, sending until COUNT
replies arrived or DEADLINE seconds passed; a request without reply until the deadline is lost. Defaults for both:
one request every 5 ms, 1000 replies, at most 5 s per controller.

Every controller is first probed (a few requests within 1 s); one that does not answer is recorded as unreachable
without the full test, so dead addresses cost 1 s instead of DEADLINE (--no-probe tests every address fully).
By default one controller is tested at a time (exact per-controller numbers). -j N tests N controllers in parallel:
much faster, but the traffic adds up on shared links (switch uplinks, DLAN) and the measuring PC, which can raise
RTT and loss. Use it for an overview and -j 1 to diagnose individual controllers.

IDs 1..141 by default (all controller addresses of the Lighthouse: floor 14 = 1..12, floors 13..2 = 13..131,
floor 1 = 132..141). Writes DIR/<protocol>_c<COUNT>_w<DEADLINE>_i<INTERVAL>ms[_j<N>].csv (e.g.
icmp_c1000_w5_i2ms.csv; default DIR: ping-results/<date>_<time>), one row per IP:
  timestamp, ip, id, transmitted, received, duplicates, errors, loss_pct, time_ms,
  rtt_min_ms, rtt_avg_ms, rtt_max_ms, rtt_mdev_ms (RTT columns empty without any reply)
errors: ICMP errors (e.g. host unreachable); udp: ICMP port unreachable or a response that is not a ping response.

analyze: per CSV file (e.g. icmp_c1000_w5_i2ms.csv), written to DIR (default: the directory of the CSV):
  <name>-per-id.svg   (or .png with --format png) packet loss and RTT (min..max, avg +- mdev) per controller ID
  <name>-global.svg   distributions over all controllers: avg RTT vs. loss, avg RTT and max RTT histograms
  <name>-outliers.csv the controllers with at least one warning and the reasons
Warnings: unreachable, duplicates, errors, and above the thresholds (options --loss, --max-rtt, --avg-rtt), whose
defaults depend on the protocol (from the CSV name; icmp for others), because linc answers UDP in software:
  icmp  loss > 1 %, max RTT > 15 ms, avg + mdev RTT > 1 ms
  udp   loss > 2 %, max RTT > 20 ms, avg + mdev RTT > 4 ms
"""

import argparse
import csv
import math
import multiprocessing
import os
import re
import select
import socket
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import matplotlib
import matplotlib.ticker

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

OK_COLOR, BAD_COLOR = "#4477aa", "#cc3311"


def plain_ticks(axis):
    """Tick labels of a log or symlog axis as written-out numbers (0.1, 1, 10) instead of powers of ten."""
    axis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
    axis.set_minor_formatter(matplotlib.ticker.NullFormatter())


def log_ticks(ax, which):
    """More labeled ticks on a log axis (after plotting, the limits must be final): the sparsest of 1-2-5, 1-2-3-5 or
    1..9 per decade with at least 4 ticks in view (else 5 rounded values spread over the view), thinned so that
    neighboring labels differ by at least 25 % and do not overlap."""
    axis = ax.xaxis if which == "x" else ax.yaxis
    lo, hi = sorted(ax.get_xlim() if which == "x" else ax.get_ylim())
    lo = max(lo, 1e-9)
    decades = range(math.floor(math.log10(lo)), math.ceil(math.log10(hi)) + 1)
    ticks = []
    for subs in ((1, 2, 5), (1, 2, 3, 5), range(1, 10)):
        ticks = [m * 10.0 ** d for d in decades for m in subs if lo <= m * 10.0 ** d <= hi]
        if len(ticks) >= 4:
            break
    if len(ticks) < 4:  # narrow range: 5 values spread over the view, rounded to 2 significant digits
        ticks = sorted({float(f"{v:.2g}") for v in np.geomspace(lo, hi, 5)[1:-1]} | set(ticks))
    thinned = []
    for t in ticks:
        if not thinned or t / thinned[-1] >= 1.25:
            thinned.append(t)
    ticks = thinned
    axis.set_major_locator(matplotlib.ticker.FixedLocator(ticks))
    axis.set_minor_locator(matplotlib.ticker.LogLocator(subs="all"))
    plain_ticks(axis)

# default warning thresholds per protocol: loss (%), max RTT (ms), avg + mdev RTT (ms)
THRESHOLDS = {"icmp": {"loss": 1.0, "max_rtt": 15.0, "avg_rtt": 1.0},
              "udp": {"loss": 2.0, "max_rtt": 20.0, "avg_rtt": 4.5}}

# defaults of both protocols
COUNT = 1000
DEADLINE_S = 5
INTERVAL_S = 0.005
# probe before the full test: PROBE_COUNT replies within 1 s, one request every PROBE_INTERVAL_S
PROBE_COUNT = 3
PROBE_INTERVAL_S = 0.1
SUBNET = "192.168.1."
LINC_UDP_PORT = 80
LINC_PING = 0x02
COLUMNS = ["timestamp", "ip", "id", "transmitted", "received", "duplicates", "errors", "loss_pct", "time_ms",
           "rtt_min_ms", "rtt_avg_ms", "rtt_max_ms", "rtt_mdev_ms"]
# "1001 packets transmitted, 1000 received, +2 duplicates, +1 errors, 0.0999001% packet loss, time 2008ms"
SUMMARY = re.compile(r"(\d+) packets transmitted, (\d+) received(?:, \+(\d+) duplicates)?(?:, \+(\d+) errors)?, "
                     r"([\d.]+)% packet loss, time (\d+)ms")
# "rtt min/avg/max/mdev = 0.109/0.134/0.503/0.028 ms, pipe 2" (missing without replies)
RTT = re.compile(r"= ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+) ms")


def row(started, ip, values, rtts=None):
    """CSV row (dict) from (transmitted, received, duplicates, errors, loss_pct, time_ms) and the RTT summary."""
    return dict(zip(COLUMNS, (started, ip, ip.rsplit(".", 1)[1], *values, *(rtts or ("",) * 4))))


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def icmp_ping(ip, count, deadline, interval):
    """One CSV row (dict) from the summary of `ping -q`."""
    started = now_iso()
    proc = subprocess.run(["ping", "-q", "-i", str(interval), "-c", str(count), "-w", str(deadline), ip],
                          capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
    s = SUMMARY.search(proc.stdout)
    r = RTT.search(proc.stdout)
    if s is None:  # ping failed to start (e.g. no route)
        print(f"  ping {ip} failed: {(proc.stderr or proc.stdout).strip()}")
        s_vals = (0, 0, 0, 0, 100, "")
    else:
        s_vals = (s[1], s[2], s[3] or 0, s[4] or 0, s[5], s[6])
    return row(started, ip, s_vals, r.groups() if r else None)


def udp_ping(ip, count, deadline, interval, port=LINC_UDP_PORT):
    """Application-level ping of linc with ping's semantics: a request every `interval` s until `count` replies
    arrived or `deadline` s passed. Replies are matched by the 16-bit request ID (ascending, wrapping)."""
    started = now_iso()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.connect((ip, port))  # receive only from the controller; ICMP port unreachable -> ConnectionRefusedError
    sock.setblocking(False)
    pending = {}  # request id -> send time (ns)
    answered = set()  # request ids with a reply (to count duplicates)
    rtts = []
    tx = errors = duplicates = 0
    t0 = time.perf_counter_ns()
    end = t0 + int(deadline * 1e9)
    next_send = t0
    try:
        while len(rtts) < count:
            now = time.perf_counter_ns()
            if now >= end:
                break
            if now >= next_send:
                rid = tx & 0xFFFF
                answered.discard(rid)  # the id is reused after 65536 requests
                pending[rid] = now
                try:
                    sock.send(bytes((LINC_PING, rid >> 8, rid & 0xFF)))
                except (ConnectionRefusedError, BlockingIOError):
                    errors += 1
                tx += 1
                next_send += int(interval * 1e9)
            readable, _, _ = select.select([sock], [], [], max(0, min(next_send, end) - time.perf_counter_ns()) / 1e9)
            if not readable:
                continue
            while True:  # drain all replies that arrived
                try:
                    data = sock.recv(64)
                except BlockingIOError:
                    break
                except ConnectionRefusedError:  # ICMP port unreachable (no linc running)
                    errors += 1
                    continue
                received = time.perf_counter_ns()
                if len(data) < 3 or data[0] != LINC_PING:
                    errors += 1
                    continue
                rid = (data[1] << 8) | data[2]
                if rid in pending:
                    rtts.append((received - pending.pop(rid)) / 1e6)
                    answered.add(rid)
                elif rid in answered:
                    duplicates += 1
    finally:
        sock.close()
    elapsed_ms = (time.perf_counter_ns() - t0) // 1_000_000
    rx = len(rtts)
    loss = 100 * (tx - rx) / tx if tx else 100
    summary = None
    if rtts:
        mean = sum(rtts) / rx
        mdev = math.sqrt(max(0.0, sum(r * r for r in rtts) / rx - mean * mean))  # as iputils ping
        summary = tuple(f"{v:.3f}" for v in (min(rtts), mean, max(rtts), mdev))
    return row(started, ip, (tx, rx, duplicates, errors, f"{loss:.6g}", elapsed_ms), summary)


PROTOCOLS = {"icmp": icmp_ping, "udp": udp_ping}


def measure(proto, ip, count, deadline, interval, probe, port):
    """Full test of one controller, after a probe if `probe`. Returns (row, skipped)."""
    ping = PROTOCOLS[proto] if proto == "icmp" else lambda *args: udp_ping(*args, port=port)
    if probe:
        r = ping(ip, PROBE_COUNT, 1, PROBE_INTERVAL_S)
        if int(r["received"]) == 0:
            return r, True
    return ping(ip, count, deadline, interval), False


def ping_all(a):
    """Pings all IDs with the protocol of the command and returns the CSV path."""
    out = Path(a.output or f"ping-results/{datetime.now():%Y-%m-%d_%H-%M-%S}")
    out.mkdir(parents=True, exist_ok=True)
    path = out / (f"{a.command}_c{a.count}_w{a.deadline}_i{a.interval * 1000:g}ms"
                  + (f"_j{a.jobs}" if a.jobs > 1 else "") + ".csv")
    ips = [f"{a.subnet}{i}" for i in range(a.first, a.last + 1)]
    print(f"{a.command}: {len(ips)} controllers, {a.count} replies, at most {a.deadline} s, every "
          f"{a.interval * 1000:g} ms, {a.jobs} in parallel{'' if a.probe else ', no probe'} -> {path}")
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()

        def record(r, skipped):
            w.writerow(r)
            f.flush()  # keep the rows of an interrupted run
            if skipped:
                print(f"{a.command} {r['ip']:>15}: no reply to the probe, unreachable"
                      + (f" ({r['errors']} errors)" if int(r["errors"]) else ""))
                return
            print(f"{a.command} {r['ip']:>15}: {r['received']}/{r['transmitted']} received, "
                  f"loss {r['loss_pct']} %, rtt min/avg/max/mdev {r['rtt_min_ms']}/{r['rtt_avg_ms']}/"
                  f"{r['rtt_max_ms']}/{r['rtt_mdev_ms']} ms"
                  + (f", {r['errors']} errors" if int(r["errors"]) else ""))

        args = (a.command, a.count, a.deadline, a.interval, a.probe, getattr(a, "port", None))
        if a.jobs == 1:
            for ip in ips:
                record(*measure(args[0], ip, *args[1:]))
        else:
            # one process per worker: the UDP ping takes its timestamps in Python, which threads would delay
            # fork: the workers start without importing this module (pandas, matplotlib) again
            pool = ProcessPoolExecutor(max_workers=a.jobs, mp_context=multiprocessing.get_context("fork"))
            try:
                for fut in as_completed([pool.submit(measure, args[0], ip, *args[1:]) for ip in ips]):
                    record(*fut.result())
            finally:
                pool.shutdown(cancel_futures=True)
    return path


def warnings(df, a):
    """Reasons per row (list of strings, empty for no warning)."""
    reasons = []
    for r in df.itertuples():
        w = []
        if r.received == 0:
            w.append("unreachable")
        elif r.loss_pct > a.loss:
            w.append(f"loss {r.loss_pct:.2f} %")
        if r.rtt_max_ms > a.max_rtt:
            w.append(f"max RTT {r.rtt_max_ms:.1f} ms")
        if r.rtt_avg_ms + r.rtt_mdev_ms > a.avg_rtt:
            w.append(f"avg RTT {r.rtt_avg_ms:.2f} +- {r.rtt_mdev_ms:.2f} ms")
        if r.duplicates > 0:
            w.append(f"{r.duplicates} duplicates")
        if r.errors > 0:
            w.append(f"{r.errors} errors")
        reasons.append(w)
    return reasons


def per_id_figure(df, a, title):
    fig, (ax_loss, ax_rtt) = plt.subplots(2, 1, sharex=True, figsize=(max(8, len(df) * 0.11), 6.5),
                                          height_ratios=(1, 2))
    ids = df["id"]
    lossy = (df["loss_pct"] > a.loss) | (df["received"] == 0)
    ax_loss.bar(ids, df["loss_pct"], color=np.where(lossy, BAD_COLOR, OK_COLOR), width=0.8)
    ax_loss.axhline(a.loss, color=BAD_COLOR, ls="--", lw=0.8, label=f"{a.loss} %")
    ax_loss.set_yscale("symlog", linthresh=0.1)
    plain_ticks(ax_loss.yaxis)
    ax_loss.set_ylim(0, 100)
    ax_loss.set_ylabel("packet loss (%)")
    dead = df[df["received"] == 0]
    if not dead.empty:
        ax_loss.scatter(dead["id"], [100] * len(dead), marker="x", color=BAD_COLOR, zorder=3, label="unreachable",
                        clip_on=False)
    ax_loss.legend(loc="upper center", fontsize="small", ncols=2)
    ax_loss.tick_params(labelbottom=True)  # controller IDs also below the loss panel

    reach = df[df["received"] > 0]
    slow = (reach["rtt_avg_ms"] + reach["rtt_mdev_ms"] > a.avg_rtt) | (reach["rtt_max_ms"] > a.max_rtt)
    colors = np.where(slow, BAD_COLOR, OK_COLOR)
    ax_rtt.vlines(reach["id"], reach["rtt_min_ms"], reach["rtt_max_ms"], colors=colors, lw=0.8, alpha=0.6,
                  label="min .. max")
    lo = (reach["rtt_avg_ms"] - reach["rtt_mdev_ms"]).clip(lower=reach["rtt_min_ms"])
    ax_rtt.vlines(reach["id"], lo, reach["rtt_avg_ms"] + reach["rtt_mdev_ms"], colors=colors, lw=3,
                  label="avg +- mdev")
    ax_rtt.scatter(reach["id"], reach["rtt_avg_ms"], c="black", s=6, zorder=3, label="avg")
    ax_rtt.axhline(a.avg_rtt, color=BAD_COLOR, ls="--", lw=0.8, label=f"avg + mdev limit {a.avg_rtt} ms")
    ax_rtt.axhline(a.max_rtt, color=BAD_COLOR, ls=":", lw=0.8, label=f"max limit {a.max_rtt} ms")
    ax_rtt.set_yscale("log")
    plain_ticks(ax_rtt.yaxis)
    ax_rtt.set_ylabel("RTT (ms)")
    ax_rtt.set_xlabel("controller ID (last byte of 192.168.1.x)")
    ax_rtt.legend(loc="upper right", fontsize="small", ncols=3)
    ax_rtt.set_xticks(ids[ids % 5 == 0])
    ax_rtt.set_xlim(ids.min() - 1, ids.max() + 1)
    log_ticks(ax_rtt, "y")
    for ax in (ax_loss, ax_rtt):
        ax.grid(axis="y", which="major", alpha=0.3)
    fig.suptitle(title)
    fig.tight_layout()
    return fig


def global_figure(df, flagged, title):
    reach = df[df["received"] > 0]
    fig, (ax_sc, ax_avg, ax_max) = plt.subplots(1, 3, figsize=(14, 4.2))

    bad = reach["id"].isin(flagged)
    ax_sc.scatter(reach["rtt_avg_ms"], reach["loss_pct"], s=14, c=np.where(bad, BAD_COLOR, OK_COLOR))
    for r in reach[bad].itertuples():
        ax_sc.annotate(str(r.id), (r.rtt_avg_ms, r.loss_pct), xytext=(3, 3), textcoords="offset points",
                       fontsize="x-small")
    ax_sc.set_xscale("log")
    ax_sc.set_yscale("symlog", linthresh=0.1)
    plain_ticks(ax_sc.yaxis)
    ax_sc.set_ylim(0, 100)
    log_ticks(ax_sc, "x")
    ax_sc.set_xlabel("avg RTT (ms)")
    ax_sc.set_ylabel("packet loss (%)")
    ax_sc.set_title("per controller")

    def log_hist(ax, values, label):
        bins = np.logspace(np.log10(values.min() * 0.9), np.log10(values.max() * 1.1), 30)
        ax.hist(values, bins=bins, color=OK_COLOR)
        ax.set_xscale("log")
        log_ticks(ax, "x")
        ax.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(integer=True))
        ax.set_xlabel(label)
        ax.set_ylabel("controllers")
        med = values.median()
        ax.axvline(med, color="black", lw=0.8, ls="--")
        ax.set_title(f"median {med:.3f} ms, p95 {values.quantile(0.95):.3f} ms")

    log_hist(ax_avg, reach["rtt_avg_ms"], "avg RTT (ms)")
    log_hist(ax_max, reach["rtt_max_ms"], "max RTT (ms)")
    tx, rx = df["transmitted"].sum(), df["received"].sum()
    fig.suptitle(f"{title}: {len(df)} controllers, {len(df) - len(reach)} unreachable, "
                 f"overall loss {100 * (tx - rx) / tx:.3f} % ({tx - rx} of {tx})")
    fig.tight_layout()
    return fig


def analyze(path, a):
    df = pd.read_csv(path).sort_values("id").reset_index(drop=True)
    for c in ("rtt_min_ms", "rtt_avg_ms", "rtt_max_ms", "rtt_mdev_ms"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    name = path.stem
    out = Path(a.output) if a.output else path.parent
    out.mkdir(parents=True, exist_ok=True)
    # thresholds: the options if given, otherwise the defaults of the protocol (icmp for CSVs of unknown protocol)
    proto = name.split("_")[0] if name.split("_")[0] in THRESHOLDS else "icmp"
    a = argparse.Namespace(**{**vars(a), **{k: v if getattr(a, k) is None else getattr(a, k)
                                            for k, v in THRESHOLDS[proto].items()}})

    df["warnings"] = ["; ".join(w) for w in warnings(df, a)]
    flagged = df[df["warnings"] != ""]
    flagged.to_csv(out / f"{name}-outliers.csv", index=False)

    title = f"{path.parent.name}/{name}" if path.parent.name else name
    kind = {"icmp": "ICMP echo: answered by the W5500 in hardware",
            "udp": "linc UDP ping: answered by linc in software, incl. lamp SPI pings"}.get(name.split("_")[0])
    if kind:
        title += f" [{kind}]"
    if (df["received"] == 0).all():
        print(f"== {path} ==\nno controller answered, no figures")
        return
    for suffix, fig in (("per-id", per_id_figure(df, a, title)), ("global", global_figure(df, flagged["id"], title))):
        fig.savefig(out / f"{name}-{suffix}.{a.format}", **({"dpi": 150} if a.format == "png" else {}))
        plt.close(fig)

    reach = df[df["received"] > 0]
    print(f"== {path} ==")
    print(f"{len(df)} controllers (IDs {df['id'].min()}..{df['id'].max()}), "
          f"avg RTT median {reach['rtt_avg_ms'].median():.3f} ms, {len(flagged)} with warnings")
    for r in flagged.itertuples():
        print(f"WARN {r.ip:>15}: {r.warnings}")
    print(f"figures and outliers in {out}/{name}-*")


HELP = """Ping test of the Lighthouse controllers (192.168.1.1-141): pings every controller, writes a CSV with
loss and RTT per controller, plots the results and warns about outliers."""

HELP_EPILOG = """examples:
  ping_analysis.py icmp                     ICMP ping of all controllers
  ping_analysis.py udp 13 131 -j 8          linc UDP ping of IDs 13..131, 8 at a time
  ping_analysis.py analyze ping-results/*/*.csv   plot and check earlier results again

Run "ping_analysis.py <command> -h" for the options of a command."""

PROTOCOL_HELP = {
    "icmp": "ICMP echo, answered by the W5500 in hardware (network and Ethernet chip only).",
    "udp": "Application-level ping of linc (UDP port 80), answered by linc in software after pinging its lamps.\n"
           "Only controllers running linc answer.",
}

PING_DESCRIPTION = """{proto_help}

Each controller gets one request every INTERVAL until COUNT replies arrived or DEADLINE passed (like ping -c -w -i);
unanswered requests count as lost. Addresses that do not answer a short probe (1 s) are recorded as unreachable and
skipped. Writes <protocol>_c<COUNT>_w<DEADLINE>_i<INTERVAL>ms[_j<JOBS>].csv to the output directory, then the
figures <name>-per-id.svg and <name>-global.svg and the warnings in <name>-outliers.csv."""

ANALYZE_DESCRIPTION = """Plots CSVs written by the icmp or udp command (<name>-per-id.svg, <name>-global.svg) and lists
the controllers with warnings (<name>-outliers.csv): unreachable, duplicates, errors, and loss or RTT above the
thresholds. The default thresholds depend on the protocol in the CSV name (icmp for unknown names)."""


def add_format_option(parser):
    parser.add_argument("-f", "--format", choices=("svg", "png"), default="svg",
                        help="file format of the figures (default svg)")


def add_threshold_options(parser, protos):
    """--loss, --max-rtt, --avg-rtt; the help shows the defaults of `protos` (None: protocol default at analysis)."""
    def defaults(key):
        return ", ".join(f"{k} {THRESHOLDS[k][key]:g}" if len(protos) > 1 else f"{THRESHOLDS[k][key]:g}"
                         for k in protos)
    g = parser.add_argument_group("warning thresholds")
    g.add_argument("--loss", type=float, metavar="PERCENT",
                   help=f"warn above this packet loss in %% (default {defaults('loss')})")
    g.add_argument("--max-rtt", type=float, metavar="MS",
                   help=f"warn above this max RTT in ms (default {defaults('max_rtt')})")
    g.add_argument("--avg-rtt", type=float, metavar="MS",
                   help=f"warn above this avg + mdev RTT in ms (default {defaults('avg_rtt')})")


def main():
    fmt = argparse.RawDescriptionHelpFormatter
    p = argparse.ArgumentParser(description=HELP, epilog=HELP_EPILOG, formatter_class=fmt)
    sub = p.add_subparsers(dest="command", required=True, title="commands", metavar="{icmp,udp,analyze}")
    for proto in PROTOCOLS:
        pp = sub.add_parser(proto, help={"icmp": "ICMP ping (W5500 hardware), then analyze",
                                         "udp": "linc UDP ping (software), then analyze"}[proto],
                            description=PING_DESCRIPTION.format(proto_help=PROTOCOL_HELP[proto]), formatter_class=fmt)
        pp.add_argument("first", type=int, nargs="?", default=1, help="first controller ID, last byte of the IP (default 1)")
        pp.add_argument("last", type=int, nargs="?", default=141, help="last controller ID (default 141)")
        g = pp.add_argument_group("measurement")
        g.add_argument("-c", "--count", type=int, default=COUNT,
                       help=f"replies to wait for per controller (default {COUNT})")
        g.add_argument("-w", "--deadline", type=int, default=DEADLINE_S,
                       help=f"time limit per controller in whole seconds (default {DEADLINE_S})")
        g.add_argument("-i", "--interval", type=float, default=INTERVAL_S,
                       help=f"time between requests in seconds (default {INTERVAL_S:g})"
                            + (", below 0.002 only as root" if proto == "icmp" else ""))
        g.add_argument("-j", "--jobs", type=int, default=1,
                       help="controllers tested at the same time (default 1); faster, but the extra traffic on "
                            "shared links can raise RTT and loss")
        g.add_argument("--no-probe", dest="probe", action="store_false",
                       help="test every address fully instead of skipping addresses without reply")
        g.add_argument("--subnet", default=SUBNET, help=f"first three bytes of the addresses (default {SUBNET})")
        if proto == "udp":
            g.add_argument("--port", type=int, default=LINC_UDP_PORT, help=f"UDP port of linc (default {LINC_UDP_PORT})")
        pp.add_argument("-o", "--output", metavar="DIR",
                        help="output directory (default ping-results/<date>_<time>)")
        add_format_option(pp)
        add_threshold_options(pp, [proto])
    pa = sub.add_parser("analyze", help="plot and check CSVs of an earlier ping", description=ANALYZE_DESCRIPTION,
                        formatter_class=fmt)
    pa.add_argument("csv", nargs="+", type=Path, help="CSV files written by the icmp or udp command")
    pa.add_argument("-o", "--output", metavar="DIR", help="output directory (default: the directory of each CSV)")
    add_format_option(pa)
    add_threshold_options(pa, list(THRESHOLDS))
    a = p.parse_args()
    if a.command in PROTOCOLS and (a.count < 1 or a.deadline < 1 or a.jobs < 1 or a.interval <= 0):
        p.error("--count, --deadline and --jobs must be at least 1, --interval positive")
    paths = [ping_all(a)] if a.command in PROTOCOLS else a.csv
    for path in paths:
        analyze(path, a)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130)
