"""The experiments of the run plan (thesis/notes/benchmark-plan.md) and the report that answers them.

Runs are assigned to an experiment by the tag in build.json (`build_benchmark.sh -e T1.1 ...`); untagged runs by
their benchmark and parameters (match). Repetitions (T2.4) are runs of the same build, so they have the same tag and
are pooled with the original runs.

The report (report.md) has one section per experiment: the research question and the expectation from the plan, the
runs with their key numbers and checks, what the numbers show (findings), the figures restricted to the
experiment's runs, and the parameters of the experiments that depend on it as build_benchmark.sh commands.
"""

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pandas as pd

from .checks import FAIL, OK, ORDER, WARN, worst
from .plots.sweeps import CAL, heatmap, sweep_figure


def _num(row, key, default=math.nan):
    v = row.get(key)
    return default if v is None or pd.isna(v) else float(v)


def _true(row, key):
    v = row.get(key)
    return isinstance(v, (bool, np.bool_)) and bool(v)


def _false(row, key):
    v = row.get(key)
    return isinstance(v, (bool, np.bool_)) and not bool(v)


def _plain_chain(row):
    """LatencyChain without the clock-sync star (`clock_sync_star=false`): the clock sync follows the chain."""
    return _is("LatencyChain")(row) and _false(row, "clock_sync_star")


def _is(bench, channel="coap"):
    return lambda r: r.get("benchmark") == bench and r.get("channel") == channel


def _period(row, default):
    return _num(row, "period_ms", default) == default


# T1.3 (benchmark-plan.md, 2026-11-27): the frame period grows with n (≈ 1.3–1.4 × the sender's P_min(n)). A Star run
# without replies and A = 0 at another period is a saturation run (T2.2).
T13_PERIOD_MS = {1: 100, 15: 100, 31: 200, 63: 500, 95: 1000, 115: 2000}
T14_N, T14_PERIOD_MS = 31, 200  # the CAL grid runs at n = 31, P = 200 ms
# The largest A of T1.4/T1.7 is the measured max plus this headroom (latency jitter between runs). p50 and p99 stay
# as measured: they are the points of the trade-off curve where tardy inputs are expected. A CoAP retransmission
# (ack timeout 2 s) is not covered by any sensible A; it shows up as a remaining tardy input.
A_HEADROOM = 1.2
T17_N = 64  # T1.7 at n = 64: below the grandmaster's saturation (n = 80/88: its clock-sync load dominates the tail)


def _t13_period(row):
    return T13_PERIOD_MS.get(int(_num(row, "n", -1))) == _num(row, "period_ms", 100)


def _star_fanout(row):
    return _is("Star")(row) and not _true(row, "replies") and _num(row, "after_ms", 0) == 0


# "shutdown" in expected: Star and FullyConnected stop when the first federate has its N_MEASUREMENTS; the stop tag is
# flooded without lead time, so federates that already passed it stop at another tag (known runtime limitation of
# request_shutdown, benchmark-plan.md "Shutdown: a flood with no lead time"). It happens after the measurements (the
# cool-down excludes the last period), so these runs stay usable.
@dataclass
class Experiment:
    id: str
    title: str
    rq: str
    expectation: str  # from the run plan
    match: Callable  # summary row -> bool, for runs without an experiment tag (the first matching experiment wins)
    sort: list  # columns that identify a run within the experiment (table order)
    columns: list  # [(summary column, header)] of the key numbers
    figures: list = field(default_factory=list)  # [(x, figure name of sweeps.SWEEPS[x])] or [("cal", suffix)]
    expected: tuple = ()  # checks whose WARN is the purpose of the experiment (not counted as a problem)
    planned: tuple = ()  # planned values of sort[0] (to see what is still missing)
    compare: tuple = ()  # other experiments whose runs are included (T2.1: the CoAP runs)
    findings: Callable = None  # (runs, all runs) -> [markdown lines]
    next: Callable = None  # (runs, all runs) -> [markdown lines]: parameters of dependent experiments
    single_points: bool = False  # figures: also draw lines with only one x value as a point (T2.6)


METRIC = [("metric_p50_us", "p50 [µs]"), ("metric_p99_us", "p99 [µs]"), ("metric_max_us", "max [µs]")]
LAG = [("lag_p99_us", "lag p99 [µs]")]
TARDY = [("tardy_fraction", "tardy / meas.")]


# --- formatting


def fmt(v):
    if v is None or (isinstance(v, float) and math.isnan(v)) or v is pd.NA:
        return "–"
    if isinstance(v, (bool, np.bool_)):
        return "yes" if v else "no"
    if isinstance(v, (int, np.integer)):
        return str(v)
    if isinstance(v, (float, np.floating)):
        if v == math.inf:
            return "∞"
        if abs(v) < 1e-9:
            return "0"
        return f"{v:.0f}" if abs(v) >= 100 else f"{v:.3g}"
    return str(v)


def literal_us(us, step=1000):
    """An LF time literal for a duration in µs, rounded up to step µs: e.g. 12000 -> 12ms, 12345 -> 13ms."""
    if us is None or math.isnan(us):
        return "?"
    v = max(step, math.ceil(us / step) * step)
    return f"{v // 1000}ms" if v % 1000 == 0 else f"{v}us"


def literal_ms(ms):
    return literal_us(ms * 1e3)


def _largest_n(d):
    return d.loc[d["n"] == d["n"].max()] if len(d) else d


def _q(d, column, how="mean"):
    return float(getattr(d[column], how)()) if len(d) and column in d else math.nan


def _range(d, column, unit="µs"):
    v = d[column].dropna()
    if v.empty:
        return "–"
    text = fmt(v.min()) if v.min() == v.max() else f"{fmt(v.min())}–{fmt(v.max())}"
    return f"{text} {unit}" if unit else text


# --- findings and next parameters per experiment


def t11_findings(d, _):
    out = []
    fit = d.dropna(subset=["per_hop_fit_us"]).sort_values("n")
    if len(fit):
        out.append(f"Cost per hop (slope of the fitted line): {_range(fit, 'per_hop_fit_us')} over n = "
                   f"{fmt(fit['n'].min())}…{fmt(fit['n'].max())} forwarders; end-to-end / (n + 1): "
                   f"{_range(fit, 'per_hop_us')}.")
    if fit["n"].nunique() >= 2:
        lo, hi = fit.groupby("n")["per_hop_fit_us"].mean().iloc[[0, -1]]
        out.append(f"Change of the per-hop cost from the shortest to the longest chain: {(hi - lo) / lo:+.0%} "
                   "(≈ 0: the cost per hop is constant, the chain scales linearly).")
    tardy = d[d["tardy_total"] > 0]
    out.append("No tardy messages, as expected (forwarders are purely reactive)." if tardy.empty else
               f"Tardy messages in {', '.join(tardy['run'])}: not expected, look at these runs.")
    return out


def t12_findings(d, _):
    out = []
    by_n = d.groupby("n")[["metric_p50_us", "metric_p99_us"]].mean()
    if len(by_n) >= 2:
        out.append(f"Round trip p50 from {fmt(by_n.iloc[0, 0])} µs (n = {fmt(by_n.index[0])}) to "
                   f"{fmt(by_n.iloc[-1, 0])} µs (n = {fmt(by_n.index[-1])}), "
                   f"×{by_n.iloc[-1, 0] / by_n.iloc[0, 0]:.2f}; p99 ×{by_n.iloc[-1, 1] / by_n.iloc[0, 1]:.2f}.")
    out.append(f"Largest n measured: {fmt(d['n'].max())} (the RAM limit is T1.5).")
    out.append(f"Tardy inputs per measurement (reordering of pings and pongs without a logical delay, the motivation "
               f"for T1.7): {_range(d, 'tardy_fraction', '')}.")
    return out


def t12_next(d, _):
    """T1.7: A ∈ {p50, p99, max} of the one-way latency (RTT/2) at n = T17_N (else the largest n) plus the error
    bound of two workers."""
    big = d[d["n"] == T17_N]
    if big.empty:
        big = _largest_n(d)
    if big.empty:
        return []
    eps = 2 * _q(big, "clock_error_p99_us")
    a = [_q(big, f"metric_{s}_us") / 2 + eps for s in ("p50", "p99", "max")]
    if any(math.isnan(v) for v in a):
        return ["T1.7: needs the round trip and the clock error bound of the largest T1.2 run."]
    a[-1] *= A_HEADROOM
    period = max(20_000, 2 * a[-1])
    return [f"T1.7 (A = RTT/2 + 2 × p99 clock error bound = {fmt(eps)} µs, at n = {fmt(big['n'].max())}, for p50/p99/max; "
            f"max × {A_HEADROOM} as headroom; P ≥ 2A):",
            f"`./build_benchmark.sh -e T1.7 FullyConnected channel=coap to_all=false maxwait=0 "
            f"n_workers={fmt(big['n'].max())} period={literal_us(period, 10_000)} "
            f"after={','.join(dict.fromkeys(literal_us(v) for v in a))} logging=OFF`"]


def t13_findings(d, _):
    out = []
    by_n = d.groupby("n")[["metric_p50_us", "metric_p99_us", "metric_max_us"]].mean()
    if len(by_n):
        out.append(f"One-way latency p50 at n = {fmt(by_n.index[0])}: {fmt(by_n.iloc[0, 0])} µs, at n = "
                   f"{fmt(by_n.index[-1])}: {fmt(by_n.iloc[-1, 0])} µs (p99 {fmt(by_n.iloc[-1, 1])} µs, max "
                   f"{fmt(by_n.iloc[-1, 2])} µs).")
    out.append("The sender sends the chunks one after the other: the latency per receiver (latency_per_federate of "
               "the largest run) should grow with the send position.")
    out.append(f"Spread of the reception times p99: {_range(d, 'spread_p99_us')}; clock error bound p99: "
               f"{_range(d, 'clock_error_p99_us')}.")
    return out


def t13_next(d, _):
    g = d[d["n"] == T14_N]
    if g.empty:
        return [f"T1.4: needs the T1.3 run at n = {T14_N}."]
    a = [literal_us(_q(g, f"metric_{s}_us") * (A_HEADROOM if s == "max" else 1)) for s in ("p50", "p99", "max")]
    w = literal_us(_q(g, "metric_p99_us"))
    fixed = (f"Star channel=coap n_receivers={T14_N} period={T14_PERIOD_MS}ms replies=false lamps=false "
             "sender_maxwait=0")
    return [f"T1.4 (A ∈ p50/p99/max × {A_HEADROOM} of the latency at n = {T14_N}, W ∈ 0/p99):",
            f"`./build_benchmark.sh -e T1.4 {fixed} after={','.join(dict.fromkeys(a))} maxwait=0,{w} logging=OFF`",
            f"`./build_benchmark.sh -e T1.4 {fixed} after={a[0]} maxwait=forever logging=OFF`"]


def _smallest_on_time(d, x, where=None):
    """Smallest value of x whose runs (mean) have no tardy inputs."""
    d = d if where is None else d[where(d)]
    on_time = d.groupby(x)["tardy_fraction"].mean()
    on_time = on_time[on_time == 0]
    return on_time.index.min() if len(on_time) else math.nan


def t14_findings(d, _):
    out = []
    w0 = lambda x: x["maxwait_ms"].fillna(0) == 0  # noqa: E731
    a = _smallest_on_time(d, "after_ms", w0)
    out.append(f"Smallest A without tardy chunks at W = 0: {fmt(a)} ms." if not math.isnan(a) else
               "Every A has tardy chunks at W = 0: a larger A is needed (plan: optional A = 2 × max).")
    for (after, maxwait), g in d.groupby(["after_ms", "maxwait_ms"], dropna=False):
        out.append(f"A = {fmt(after)} ms, W = {fmt(maxwait)} ms: tardy {fmt(_q(g, 'tardy_fraction'))} per chunk, "
                   f"lag p99 {fmt(_q(g, 'lag_p99_us'))} µs, latency p50 {fmt(_q(g, 'metric_p50_us'))} µs.")
    return out


def t14_next(d, _):
    a = _smallest_on_time(d, "after_ms", lambda x: x["maxwait_ms"].fillna(0) == 0)
    if math.isnan(a):
        return []
    return [f"Smallest A without tardy chunks at W = 0: {fmt(a)} ms (Lighthouse demo with a large A)."]


def t16_findings(d, _):
    out = []
    for n, g in d.groupby("n"):
        out.append(f"n = {fmt(n)}: spread of the beats p50 {fmt(_q(g, 'spread_p50_us'))} µs, p99 "
                   f"{fmt(_q(g, 'spread_p99_us'))} µs; clock error bound p99 {fmt(_q(g, 'clock_error_p99_us'))} µs "
                   "per federate (two federates: up to twice that).")
    out.append("spread.svg of each run: the measured spread against its clock-sync uncertainty band.")
    return out


def t18_findings(d, _):
    """d: the T1.8 runs and the T1.6 runs (compare); the 1-s point is T1.6 at the n of T1.8."""
    t18 = d[d["experiment"] == "T1.8"]
    if t18.empty:
        return []
    n = t18["n"].max()
    g = d[d["n"] == n].assign(sync_ms=lambda x: x["clock_sync_period_ms"].fillna(1000))
    out = []
    for sync_ms, r in g.groupby("sync_ms"):
        out.append(f"n = {fmt(n)}, clock-sync period {fmt(sync_ms / 1000)} s: clock error bound p99 "
                   f"{fmt(_q(r, 'clock_error_p99_us'))} µs, spread p50 {fmt(_q(r, 'spread_p50_us'))} µs / p99 "
                   f"{fmt(_q(r, 'spread_p99_us'))} µs, lag p99 {fmt(_q(r, 'lag_p99_us'))} µs, max. CPU (main) "
                   f"{fmt(_q(r, 'cpu_main_max_pct'))} %, converged after {fmt(_q(r, 'convergence_max_s'))} s.")
    if g["sync_ms"].nunique() >= 2:
        lo, hi = g.loc[g["sync_ms"].idxmin()], g.loc[g["sync_ms"].idxmax()]
        out.append(f"{fmt(hi['sync_ms'] / 1000)} s instead of {fmt(lo['sync_ms'] / 1000)} s: max. CPU (main) "
                   f"{fmt(lo['cpu_main_max_pct'])} → {fmt(hi['cpu_main_max_pct'])} %, clock error p99 "
                   f"{fmt(lo['clock_error_p99_us'])} → {fmt(hi['clock_error_p99_us'])} µs.")
    return out


def t26_findings(d, _):
    """d: the T2.6 runs (grandmaster on the server) and the T1.6 runs (embedded grandmaster, compare)."""
    out = []
    t26 = d[d["experiment"] == "T2.6"]
    for n, r in t26.groupby("n"):
        ref = d[(d["experiment"] == "T1.6") & (d["n"] == n)]
        line = (f"n = {fmt(n)}, grandmaster on the server: clock error bound p99 {fmt(_q(r, 'clock_error_p99_us'))} "
                f"µs, spread p50 {fmt(_q(r, 'spread_p50_us'))} µs / p99 {fmt(_q(r, 'spread_p99_us'))} µs, lag p99 "
                f"{fmt(_q(r, 'lag_p99_us'))} µs")
        if len(ref):
            line += (f"; embedded grandmaster (T1.6): {fmt(_q(ref, 'clock_error_p99_us'))} µs, "
                     f"{fmt(_q(ref, 'spread_p50_us'))} / {fmt(_q(ref, 'spread_p99_us'))} µs, "
                     f"{fmt(_q(ref, 'lag_p99_us'))} µs (clock error ×"
                     f"{_q(r, 'clock_error_p99_us') / _q(ref, 'clock_error_p99_us'):.2f})")
        out.append(line + ".")
    return out


def t17_findings(d, all_runs):
    out = []
    a = _smallest_on_time(d, "after_ms")
    out.append(f"Smallest A without tardy messages: {fmt(a)} ms." if not math.isnan(a) else
               "Every A has tardy messages: a larger A is needed (plan: optional A = 2 × max).")
    t14 = all_runs[all_runs["experiment"] == "T1.4"]
    a14 = _smallest_on_time(t14, "after_ms", lambda x: x["maxwait_ms"].fillna(0) == 0) if len(t14) else math.nan
    if not math.isnan(a14) and not math.isnan(a):
        out.append(f"Star (T1.4): smallest A without tardy chunks at W = 0 is {fmt(a14)} ms. There only the "
                   "receiver's clock error counts (the sender is the grandmaster), here the errors of both workers.")
    for after, g in d.groupby("after_ms"):
        out.append(f"A = {fmt(after)} ms: tardy {fmt(_q(g, 'tardy_fraction'))} per measurement, round trip p50 "
                   f"{fmt(_q(g, 'metric_p50_us'))} µs (≈ 2A expected), lag p99 {fmt(_q(g, 'lag_p99_us'))} µs.")
    return out


def t21_findings(d, _):
    out = []
    for bench, g in d.groupby("benchmark"):
        p50 = g.pivot_table(index="n", columns="channel", values="metric_p50_us", aggfunc="mean")
        if {"coap", "tcp"} <= set(p50.columns):
            both = p50.dropna()
            if len(both):
                ratios = ", ".join(f"n = {fmt(n)}: ×{r:.2f}" for n, r in (both["tcp"] / both["coap"]).items())
                out.append(f"{bench}: TCP / CoAP p50 {ratios}.")
        largest = g.groupby("channel")["n"].max()
        out.append(f"{bench}: largest n " + ", ".join(f"{c.upper()} {fmt(v)}" for c, v in largest.items()) + ".")
    return out


def t22_findings(d, _):
    """Per n: the periods with and without saturation, and the smallest one that is not saturated (the T1.3 run of
    each n is included as the unsaturated reference)."""
    out = []
    for n, gn in d.groupby("n"):
        ok = []
        for period, g in gn.groupby("period_ms"):
            tardy = _q(g, "tardy_fraction")
            if tardy == 0 and not (g["saturated"]).any():
                ok.append(period)
            out.append(f"n = {fmt(n)}, P = {fmt(period)} ms: tardy {fmt(tardy)} per chunk, lag trend "
                       f"{fmt(_q(g, 'lag_trend_us_per_s'))} µs/s, lag p99 {fmt(_q(g, 'lag_p99_us'))} µs.")
        out.append(f"n = {fmt(n)}: smallest period without tardy chunks and without a growing lag: {fmt(min(ok))} ms "
                   f"({1000 / min(ok):.1f} frames/s)." if ok else f"n = {fmt(n)}: every period is saturated.")
    return out


def t23_findings(d, _):
    out = []
    # Tardy pings are structural here (after 0, @maxwait(0): a ping tagged k * P arrives after the receiver's own
    # timer at k * P has run), so only incomplete rounds and a growing lag mean saturation.
    d = d.assign(coap_send_queue=d.get("coap_send_queue", np.nan))
    ok = d[(d["incomplete_round_fraction"] == 0) & ~d["saturated"]]
    out.append(f"Largest n at which every round fits into the period (no incomplete rounds, no growing lag): "
               f"{fmt(ok['n'].max())}." if len(ok) else "Every n is saturated.")
    for (n, p, q), g in d.groupby(["n", "period_ms", "coap_send_queue"], dropna=False):
        out.append(f"n = {fmt(n)}, P = {fmt(p)} ms, send queue {fmt(q)}: round completion time p50 "
                   f"{fmt(_q(g, 'metric_p50_us'))} µs, p99 {fmt(_q(g, 'metric_p99_us'))} µs "
                   f"({fmt(_q(g, 'metric_p50_us') / 1000 / n)} ms per worker), incomplete rounds "
                   f"{fmt(_q(g, 'incomplete_round_fraction'))}, measuring federates {fmt(_q(g, 'measuring_federates'))}"
                   f" of {fmt(n)}, min. idle {fmt(_q(g, 'cpu_idle_min_pct'))} %.")
    return out


def t25_findings(d, _):
    out = []
    d = d.assign(reply_after_ms=d.get("reply_after_ms", 0), sender_maxwait_ms=d.get("sender_maxwait_ms", 0))
    for (n, dd, ws), g in d.groupby(["n", "reply_after_ms", "sender_maxwait_ms"], dropna=False):
        out.append(f"n = {fmt(n)}, D = {fmt(dd)} ms, W_s = {fmt(ws)} ms: complete aggregates "
                   f"{fmt(_q(g, 'completeness'))} of the frames, late replies {fmt(_q(g, 'late_reply_fraction'))} per "
                   f"reply, aggregate lag p99 {fmt(_q(g, 'aggregate_lag_p99_us'))} µs, receivers' latency p50 "
                   f"{fmt(_q(g, 'metric_p50_us'))} µs.")
    return out


def t25_next(d, all_runs):
    if d.empty:
        return ["T2.5 (aggregation window D = reply_after, W_s = 0; D < period):",
                "`./build_benchmark.sh -e T2.5 Star n_receivers=15 replies=true after=0 sender_maxwait=0 "
                "period=200ms reply_after=60ms,100ms,140ms`"]
    return []


EXPERIMENTS = [
    Experiment("T1.1", "LatencyChain, CoAP: latency vs. hops", "RQ2",
               "The latency grows linearly with the hops (constant cost per hop); no tardy messages.",
               lambda r: _is("LatencyChain")(r) and not _plain_chain(r), ["n", "clock_sync_period_ms"],
               [*METRIC, ("per_hop_us", "e2e/(n+1) [µs]"), ("per_hop_fit_us", "fit [µs/hop]"), *LAG,
                ("tardy_total", "tardy")],
               # n = forwarders (n_fwds + 1); 111 and 114 with clock_sync_period = 2 s (114: the pool without .14–.16 and .101)
               [("n", "metric"), ("n", "per_hop"), ("n", "clock_error")], planned=(7, 15, 31, 63, 95, 111, 114),
               findings=t11_findings),
    Experiment("T1.1-plain", "LatencyChain without the clock-sync star: clock sync along the chain", "RQ1, RQ2",
               "The clock sync along the chain is string-unstable: the deep forwarders converge late or never and "
               "their clock error adds to the measured latency (comparison with the star at the same n).",
               _plain_chain, ["n", "clock_sync_star"],
               [*METRIC, ("per_hop_fit_us", "fit [µs/hop]"), ("clock_error_p99_us", "clock err p99 [µs]"),
                ("convergence_max_s", "converged [s]")],
               [("n", "metric"), ("n", "clock_error")], expected=("clock_sync",), planned=(7, 15, 31),
               compare=("T1.1",)),
    Experiment("T1.2", "FullyConnected, CoAP, single destination: round trip vs. peers", "RQ1, RQ2",
               "The round trip grows with n (more peers per federate); tardy inputs are reordering (expected).",
               lambda r: _is("FullyConnected")(r) and not _true(r, "to_all") and _num(r, "after_ms", 0) == 0,
               ["n"], [*METRIC, *LAG, *TARDY], [("n", "metric"), ("n", "lag")], expected=("tardy", "shutdown"),
               planned=(2, 16, 32, 64, 80, 88), findings=t12_findings, next=t12_next),
    Experiment("T1.3", "Star, CoAP: fan-out", "RQ2, RQ3",
               "The one-way latency grows with n (sequential sends of the sender); never tardy (A = 0).",
               lambda r: _star_fanout(r) and _t13_period(r),
               ["n"], [*METRIC, ("spread_p99_us", "spread p99 [µs]"), ("clock_error_p99_us", "clock err p99 [µs]")],
               [("n", "metric"), ("n", "spread"), ("n", "clock_error")], expected=("shutdown",),
               planned=tuple(T13_PERIOD_MS),
               findings=t13_findings, next=t13_next),
    Experiment("T1.4", "CAL trade-off on the star, CoAP", "RQ2",
               "Larger A: fewer tardy chunks, higher latency; larger W: fewer tardy chunks, higher lag; W = forever: "
               "no tardy chunks, lag = max(0, latency − A).",
               lambda r: _is("Star")(r) and not _true(r, "replies") and _num(r, "after_ms", 0) > 0,
               ["after_ms", "maxwait_ms"], [("metric_p50_us", "latency p50 [µs]"), *LAG, *TARDY],
               [("cal", "tardy"), ("cal", "lag_p99")], expected=("tardy", "shutdown"), findings=t14_findings, next=t14_next),
    Experiment("T1.6", "Metronome, CoAP: simultaneity without messages", "RQ2",
               "The spread of the beats is within the clock-sync uncertainty.",
               _is("Metronome"), ["n"],
               [("spread_p50_us", "spread p50 [µs]"), ("spread_p99_us", "spread p99 [µs]"),
                ("clock_error_p99_us", "clock err p99 [µs]"), *LAG],
               [("n", "spread"), ("n", "clock_error")], planned=(15, 60, 115), findings=t16_findings),
    Experiment("T1.7", "FullyConnected with a delay A, CoAP: consistency all-to-all", "RQ2",
               "No tardy messages from A ≈ max on; round trip ≈ 2A.",
               lambda r: _is("FullyConnected")(r) and not _true(r, "to_all") and _num(r, "after_ms", 0) > 0,
               ["after_ms"], [*TARDY, ("metric_p50_us", "RTT p50 [µs]"), *LAG],
               [("after_ms", "tardy"), ("after_ms", "lag")], expected=("tardy", "shutdown"), findings=t17_findings),
    Experiment("T2.1", "TCP vs. CoAP", "RQ1, RQ2",
               "TCP: fewer federates fit into RAM (a thread per peer, ≤ 25 peers with 96-B buffers and a 2-KB "
               "receive-thread stack; 20 with the default sizes, T1.5); latency, and for Metronome the "
               "clock error and spread (clock sync over TCP), compared at the same n.",
               lambda r: r.get("channel") == "tcp" and not (isinstance(r.get("native_federates"), str) and r.get("native_federates")), ["benchmark", "n"],
               [*METRIC, ("clock_error_p99_us", "clock err p99 [µs]"), *LAG],
               [("n", "metric"), ("n", "lag")], compare=("T1.1", "T1.2", "T1.3", "T1.6"), findings=t21_findings),
    Experiment("T2.2", "Saturation of the star: maximum frame rate", "RQ2, RQ3",
               "Below some period, chunks become tardy or the lag keeps growing.",
               # A = 0, two periods around P_min(n) per n (the T1.3 period of each n is the unsaturated reference)
               lambda r: _star_fanout(r) and not _t13_period(r),
               ["n", "period_ms"], [*TARDY, ("lag_trend_us_per_s", "lag trend [µs/s]"), *LAG, ("metric_p99_us", "p99 [µs]")],
               [("period_ms", "lag"), ("period_ms", "lag_trend")], expected=("tardy", "saturation", "shutdown"),
               planned=(31, 63, 95), compare=("T1.3",), findings=t22_findings),
    Experiment("T2.3", "FullyConnected, all destinations: stress test", "RQ2",
               "Messages per round ~ n²: from some n on, the round completion time (round start until the last pong) "
               "exceeds the period, so rounds stay incomplete.",
               lambda r: _is("FullyConnected")(r) and _true(r, "to_all"), ["n"],
               [*METRIC, ("incomplete_round_fraction", "incomplete rounds"), *TARDY, *LAG],
               [("n", "metric"), ("n", "incomplete_rounds"), ("n", "tardy")], expected=("tardy", "saturation", "shutdown"), planned=(4, 8, 16, 24, 32),
               findings=t23_findings),
    Experiment("T2.5", "Fan-in on the star (replies)", "RQ2, RQ3",
               "Larger aggregation window D (reply_after): more complete aggregates, fewer late replies, higher latency of the aggregate.",
               lambda r: _is("Star")(r) and _true(r, "replies"), ["n", "reply_after_ms", "sender_maxwait_ms"],
               [("completeness", "complete"), ("late_reply_fraction", "late / reply"),
                ("aggregate_lag_p99_us", "agg. lag p99 [µs]"), ("metric_p50_us", "latency p50 [µs]")],
               [("reply_after_ms", "completeness"), ("reply_after_ms", "aggregate_lag")], expected=("tardy", "shutdown"),
               planned=(15, 31), findings=t25_findings, next=t25_next),
    # Experiments added on 2026-11-27 / 2026-12-02. Runs are assigned by their tag (-e); the rules only catch untagged
    # runs that no experiment above takes.
    Experiment("T1.8", "Clock-sync period at a hub (Metronome)", "RQ1, RQ2",
               "A longer clock-sync period lowers the grandmaster's load (CPU, beat lag) at the price of a larger "
               "clock error and a slower convergence.",
               lambda r: _is("Metronome")(r) and _num(r, "clock_sync_period_ms", 1000) != 1000,
               ["clock_sync_period_ms"],
               [("spread_p99_us", "spread p99 [µs]"), ("clock_error_p99_us", "clock err p99 [µs]"), *LAG,
                ("cpu_main_max_pct", "max. CPU main [%]"), ("convergence_max_s", "converged [s]")],
               [("clock_sync_period_ms", "clock_error"), ("clock_sync_period_ms", "spread"),
                ("clock_sync_period_ms", "cpu")],
               planned=(2000, 5000), compare=("T1.6",), findings=t18_findings),
    Experiment("T2.6", "Grandmaster on the server (Metronome)", "RQ1, RQ2",
               "With the conductor on the server, the hub limit of the embedded conductor (its clock-sync load) "
               "disappears: same or smaller spread and clock error at n = 114.",
               lambda r: r.get("benchmark") == "Metronome" and r.get("native_federates") == "conductor", ["n"],
               [("spread_p50_us", "spread p50 [µs]"), ("spread_p99_us", "spread p99 [µs]"),
                ("clock_error_p99_us", "clock err p99 [µs]"), *LAG],
               [("n", "clock_error"), ("n", "spread")], planned=(114,), compare=("T1.6",), findings=t26_findings,
               single_points=True),
    # Lighthouse demo (Tier 3 since 2026-12-11, lamps on), tagged -e T2.7b so its frame-rate sweep is still analysed.
    Experiment("T2.7b", "Lighthouse: the server as sender", "RQ3",
               "The server sends in parallel: the latency is flat over the receivers; the maximum frame rate at "
               "n = 115 is far above the embedded sender's (≈ 0.5–0.7 fps).",
               lambda r: r.get("benchmark") == "Star" and r.get("native_federates") == "sender",
               ["replies", "period_ms"], [*METRIC, *TARDY, ("lag_trend_us_per_s", "lag trend [µs/s]"), *LAG],
               [("period_ms", "lag"), ("period_ms", "lag_trend")], expected=("tardy", "saturation", "shutdown"),
               planned=(False, True)),
]
BY_ID = {e.id: e for e in EXPERIMENTS}


def assign(summary):
    """The experiment of every run: its tag, else the first experiment whose match accepts it (else empty)."""
    def experiment(row):
        tag = row.get("experiment")
        if isinstance(tag, str) and tag:
            return tag
        return next((e.id for e in EXPERIMENTS if e.match(row)), "")

    return summary.apply(experiment, axis=1) if len(summary) else pd.Series(dtype=str)


def _status(run, checks, expected):
    """Worst check of a run, ignoring the checks expected in its experiment; with the problems as text."""
    c = checks[checks["run"] == run]
    counted = c[~c["check"].isin(expected)]
    status = worst(counted["status"])
    issues = [f"{r.check} {r.status}" for r in counted.itertuples() if r.status != OK]
    exp = [f"{r.check} (expected)" for r in c.itertuples() if r.check in expected and r.status != OK]
    return status, ", ".join(issues + exp)


def write_report(summary, checks, out, figures):
    """report.md in out; figures: FigureWriter of out/experiments. summary: with experiment and saturated columns."""
    per_run = checks.groupby("run")["status"].agg(worst)
    counts = ", ".join(f"{(per_run == s).sum()} {s}" for s in (OK, WARN, FAIL))
    lines = ["# Experiment report", "",
             f"{len(summary)} runs. Run checks: {counts} (details in checks.md; below, deviations that are the "
             "purpose of an experiment are marked as expected). Statistics after the warm-up; times in µs unless "
             "noted.", "",
             "| experiment | RQ | runs | OK / WARN / FAIL | missing (planned) |", "|---|---|---|---|---|"]
    sections = []
    for e in EXPERIMENTS:
        own = summary[summary["experiment"] == e.id]
        runs = summary[summary["experiment"].isin((e.id, *e.compare))]
        statuses = [_status(r, checks, e.expected)[0] for r in own["run"]]
        counts = " / ".join(str(statuses.count(s)) for s in (OK, WARN, FAIL))
        missing = sorted(set(e.planned) - set(own[e.sort[0]].dropna().astype(float))) if e.planned else []
        lines.append(f"| {e.id} | {e.rq} | {len(own)} | {counts} | "
                     f"{', '.join(fmt(m) for m in missing) or '–'} |")
        sections += _section(e, own, runs, summary, checks, figures)
    other = summary[~summary["experiment"].isin(BY_ID)]
    if len(other):
        sections += ["## Runs of no experiment", "", *(f"- {r.run} ({r.benchmark}, tag {r.experiment or '–'})"
                                                       for r in other.itertuples()), ""]
    path = out / "report.md"
    path.write_text("\n".join(lines + [""] + sections))
    print(f"  {path}")


def _section(e, own, runs, summary, checks, figures):
    s = [f"## {e.id}: {e.title}", "", f"**{e.rq}.** Expected (plan): {e.expectation}", ""]
    if e.compare:  # only the benchmarks that the experiment's own runs have (T2.1: those with TCP runs)
        runs = runs[runs["benchmark"].isin(own["benchmark"])]
    if runs.empty:
        s += ["No runs yet.", ""]
        if e.next:
            s += ["### Next", "", *e.next(own, summary), ""]
        return s
    expected = {r: BY_ID[x].expected if x in BY_ID else () for r, x in zip(runs["run"], runs["experiment"])}
    table = runs.sort_values(e.sort)
    cols = [c for c, _ in e.columns]
    s += ["| run | " + " | ".join(e.sort) + " | " + " | ".join(h for _, h in e.columns) + " | checks |",
          "|---|" + "---|" * (len(e.sort) + len(e.columns) + 1)]
    for _, r in table.iterrows():
        status, issues = _status(r["run"], checks, expected[r["run"]])
        mark = {OK: "OK", WARN: "**WARN**", FAIL: "**FAIL**"}[status]
        s.append(f"| {r['run']} | " + " | ".join(fmt(r.get(k)) for k in e.sort) + " | "
                 + " | ".join(fmt(r.get(c)) for c in cols) + f" | {mark}{': ' + issues if issues else ''} |")
    s.append("")
    usable = runs[[_status(r, checks, expected[r])[0] != FAIL for r in runs["run"]]]
    if len(usable) < len(runs):
        s += [f"Findings and figures without the {len(runs) - len(usable)} failed runs.", ""]
    if e.findings:
        s += ["### Findings", "", *(f"- {f}" for f in e.findings(usable[usable["experiment"] == e.id]
                                                               if not e.compare else usable, summary)), ""]
    links = _figures(e, usable, figures)
    if links:
        s += ["### Figures", "", *links, ""]
    if e.next:
        nxt = e.next(usable[usable["experiment"] == e.id], summary)
        if nxt:
            s += ["### Next", "", *nxt, ""]
    return s


def _figures(e, runs, figures):
    links = []
    for bench, g in runs.groupby("benchmark"):
        prefix = f"{e.id}_{bench}" if runs["benchmark"].nunique() > 1 else e.id
        for x, name in e.figures:
            file_name = f"{prefix}_{name}_vs_{x}" if x != "cal" else f"{prefix}_cal_{name}"
            if x == "cal":
                column, label, number = next((c, lbl, f) for n, c, lbl, f in CAL if n == name)
                written = heatmap(g, column, label.format(metric=g["metric"].iloc[0]), number, figures, file_name)
            else:
                written = sweep_figure(g, x, name, figures, file_name, single_points=e.single_points)
            if written:
                links.append(f"![{file_name}](experiments/{file_name}.{figures.fmt})")
    return links
