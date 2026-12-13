"""Statistics of a run: the main metric, per-tag aggregates, the spread across federates and the summary tables."""

from functools import cache

import numpy as np
import pandas as pd

from . import clocksync
from .benchmarks import is_per_round
from .results import NS_PER_S
from .runtime import runtime_table
from .shutdown import missing_shutdown, shutdown_delay, shutdown_table

META_KEYS = ["experiment", "benchmark", "n", "channel", "after_ms", "maxwait_ms", "sender_maxwait_ms", "reply_after_ms", "period_ms", "to_all",
             "replies", "clock_sync_period_ms", "clock_sync_star", "native_federates", "coap_send_queue", "coap_stats", "logging", "label"]


def stats_us(values, prefix, which=("p50", "p99", "max")):
    """Statistics in µs of ns values, as {"<prefix>_<stat>_us": value}. values is a Series (scalars) or a
    SeriesGroupBy (Series per group). Stats: "pXX" (percentile), "max", "mean"."""

    def stat(s):
        if s in ("max", "mean"):
            return getattr(values, s)()
        return values.quantile(int(s[1:]) / 100)

    return {f"{prefix}_{s}_us": stat(s) / 1e3 for s in which}


def main_federates(run):
    """Measurements the main metric is taken from: the source of a chain (it measures the whole chain), otherwise all
    non-special federates."""
    m = run.measurements
    if run.bench.is_chain and (m["id"] == run.special_id).any():
        return m[m["id"] == run.special_id]
    return run.workers if len(run.workers) else m


def main_metric(run):
    """Samples (ns) of the main metric of the benchmark after the warm-up."""
    f = main_federates(run)
    return f.loc[f["steady"], run.bench.metric]


def per_tag(df, column):
    """Median and maximum of a column across federates per logical time (t = s since the start)."""
    g = df.groupby("logical")
    return pd.DataFrame({"t": g["t"].first(), "median": g[column].median(), "max": g[column].max()})


@cache
def spread_per_tag(run):
    """Simultaneity: per logical time at which at least two federates reacted, the spread of their physical times and
    its clock-sync uncertainty (sum of the two largest error bounds; NaN if one is unknown). None if fewer than two
    federates measured."""
    w = run.workers
    if w["id"].nunique() < 2:
        return None
    g = w.assign(bound=clocksync.error_bound_at(run, w)).groupby("logical")
    df = pd.DataFrame({
        "t": g["t"].first(),
        "count": g.size(),
        "spread": (g["physical"].max() - g["physical"].min()).astype(float),
        "bound": g["bound"].apply(lambda b: b.nlargest(2).sum() if b.notna().all() else np.nan),
        "steady": g["steady"].first(),
    })
    return df[df["count"] >= 2]


def hop_latency(run):
    """Chain: median latency (ns) per hop count after the warm-up. The forwarder with bank index i measures the
    latency up to hop i + 1; the source measures the end-to-end latency, n + 1 hops (back to the source)."""
    if not run.bench.is_chain:
        return pd.Series(dtype=float)
    steady = run.steady
    hops = steady[steady["id"] != run.special_id].groupby("x")["latency"].median()
    source = steady.loc[steady["id"] == run.special_id, "latency"]
    if len(source):
        hops[run.meta["n"] + 1] = source.median()
    return hops.astype(float)


def per_hop_cost(run):
    """Chain: cost of one hop (ns), as the end-to-end median / (n + 1) and as the slope of a line fitted to the
    median latency per hop (its intercept is the constant cost, e.g. of the source's reactions). NaN if unknown."""
    hops = hop_latency(run)
    e2e = hops.get(run.meta["n"] + 1, np.nan) / (run.meta["n"] + 1) if len(hops) else np.nan
    slope, intercept = np.polyfit(hops.index, hops, 1) if len(hops) >= 2 else (np.nan, np.nan)
    return {"per_hop": e2e, "per_hop_fit": slope, "per_hop_fit_intercept": intercept}


def has_fan_in(run):
    """Star with replies: the sender records one measurement per complete aggregate of the receivers' replies."""
    return run.special_id is not None and run.bench.name in ("Star", "Lighthouse") and bool(run.meta.get("replies"))


def aggregates(run):
    """Measurements of the sender of a fan-in: one per complete aggregate (latency = round trip on the sender's
    clock, lag = physical - logical at the reply tag)."""
    return run.measurements[run.measurements["id"] == run.special_id]


def _steady_aggregates(w, agg):
    """Aggregates of steady frames. An aggregate's tag is its frame's tag + D, so its own steady flag can admit one
    frame more at the window's end than the frames counted (completeness > 1); match each to the latest frame at or
    before its tag instead."""
    steady = np.sort(w.loc[w["steady"], "logical"].unique())
    frames = np.sort(w["logical"].unique())
    if not len(steady) or agg.empty:
        return 0
    idx = np.searchsorted(frames, agg["logical"].to_numpy(), side="right") - 1
    own = frames[idx[idx >= 0]]
    return int(np.isin(np.unique(own), steady).sum())


def fan_in(run):
    """Fan-in statistics (empty without replies). A frame is complete if all n replies arrived on time; every late
    reply is a tardy input of the sender. Frames are the logical times at which the receivers got a chunk (a late
    chunk keeps its time, it is only processed one microstep later)."""
    if not has_fan_in(run):
        return {}
    w, agg = run.workers, aggregates(run)
    frames, steady_frames = w["logical"].nunique(), w.loc[w["steady"], "logical"].nunique()
    late = int(run.tardy.get(run.special_id, 0))
    return {
        "frames": frames,
        "complete_aggregates": len(agg),
        "completeness": _steady_aggregates(w, agg) / steady_frames if steady_frames else np.nan,
        "late_replies": late,
        "late_reply_fraction": late / (frames * run.meta["n"]) if frames else np.nan,
        **stats_us(agg.loc[agg["steady"], "latency"], "aggregate_rtt"),
        **stats_us(agg.loc[agg["steady"], "lag"], "aggregate_lag"),
    }


def round_table(run):
    """FullyConnected with to_all (see benchmarks.is_per_round): per worker the rounds after the warm-up that had
    their whole period before the shutdown, how many of them completed (one measurement each) and how many did not
    (not all pongs back before the next round started). A measurement belongs to round
    floor((logical - first round) / period). Empty if not per round, or without the period
    or shutdown records. With the timer offset `warmup` of the program, round k starts at start + warmup + k * period."""
    columns = ["rounds", "complete_rounds", "incomplete_rounds"]
    period = run.meta.get("period_ms")
    if not is_per_round(run.bench, run.meta) or not period or run.shutdown.empty:
        return pd.DataFrame(columns=columns)
    p = int(period * 1e6)
    t0 = run.start + int(run.meta.get("warmup_ms", 0) * 1e6)  # start of round 0
    first = max(0, -(-(run.warmup_end - t0) // p))  # first round that starts after the warm-up of the analysis
    rows = {}
    for i, s in run.shutdown.iterrows():
        if pd.isna(s["shutdown_time"]):
            continue
        last = (int(s["shutdown_time"]) - t0) // p - 1  # last round whose period ended by the shutdown
        rounds = max(0, last - first + 1)
        m = run.measurements[run.measurements["id"] == i]
        k = (m["logical"] - t0) // p
        complete = int(((k >= first) & (k <= last)).sum())
        rows[i] = (rounds, complete, rounds - complete)
    return pd.DataFrame.from_dict(rows, orient="index", columns=columns)


def rounds_summary(run):
    """Totals of round_table over the workers ({} if not per round): incomplete_round_fraction = 0 means that every
    round fit into the period."""
    t = round_table(run)
    if t.empty:
        return {}
    total = int(t["rounds"].sum())
    return {"complete_rounds": int(t["complete_rounds"].sum()), "incomplete_rounds": int(t["incomplete_rounds"].sum()),
            "incomplete_round_fraction": t["incomplete_rounds"].sum() / total if total else np.nan}


def lag_trend(run):
    """Slope of the median lag over time after the warm-up in µs/s (clearly > 0: the system is saturated)."""
    tags = per_tag(main_federates(run), "lag")
    tags = tags[tags["t"] >= (run.warmup_end - run.start) / NS_PER_S]
    return np.polyfit(tags["t"], tags["median"], 1)[0] / 1e3 if len(tags) >= 3 else np.nan


def federate_table(run, threshold_ns):
    """One row per federate, also for expected federates without results (has_results = False)."""
    steady = run.steady.groupby("id")
    rounds = clocksync.steady_rounds(run).groupby("id")
    growth = clocksync.bound_growth(run)
    growth = growth[growth["synced_time"] >= run.warmup_end].groupby("id")["growth"]
    t = pd.DataFrame(index=pd.Index(sorted(set(run.ids) | set(run.expected_ids or [])), name="id"))
    t["has_results"] = t.index.isin(run.ids)
    # the board the federate ran on (placement.json of run_benchmarks.py; without it the id is the board)
    t["controller"] = [run.controllers.get(i, i) for i in t.index]
    t["bank_index"] = run.bank_index(t.index)
    t["special"] = t.index == run.special_id
    t["measurements"] = run.measurements.groupby("id").size()
    t["steady_measurements"] = steady.size()
    t = t.fillna({"measurements": 0, "steady_measurements": 0})
    t = t.assign(**stats_us(steady["latency"], "latency"), **stats_us(steady["lag"], "lag"))
    t["tardy_count"] = run.tardy
    if run.has_tardy_flags:
        t["tardy_steady"] = run.steady_tardy()
    t["clock_rounds"] = run.clock_rounds
    t["grandmaster"] = t.index.isin(run.grandmasters)
    t["hops"] = clocksync.hops(run)
    t["convergence_s"] = clocksync.convergence_time(run, threshold_ns)
    t = t.assign(**stats_us(rounds["error_bound"], "clock_error"), **stats_us(rounds["rtt"], "clock_rtt"))
    t["bound_growth_p50_ppm"] = growth.median() * 1e6
    t["drift_ppm"] = clocksync.drift_ppm(run)
    results = clocksync.round_results(run).reindex(run.clock_rounds.index, fill_value=0)  # 0 also on the grandmaster
    t = t.join(results.add_prefix("rounds_"))
    t["boot_to_start_ms"] = run.startup["boot_to_start"] / 1e6
    t["startup_lag_us"] = run.startup["startup_lag"] / 1e3
    rounds = round_table(run)
    if len(rounds):
        t = t.join(rounds)
    if not run.shutdown.empty:
        s = shutdown_table(run)
        t["shutdown"] = t.index.isin(s.index)
        t["shutdown_consistent"] = s["consistent"]
        t["shutdown_requested"] = s["requested"]
        t["shutdown_propagation_us"] = s["propagation"] / 1e3
        t["shutdown_lag_us"] = s["shutdown_lag"] / 1e3
    rt = runtime_table(run)
    if len(rt):
        t = t.join(rt)
    return t.reset_index()


def tardy_summary(run):
    """Late inputs of the non-special federates per measurement (late inputs of the special federate, e.g. replies of
    a fan-in, are in fan_in). With the per-measurement flags (firmware since 2026-12-10), only the steady measurements
    count, the same window as the latencies; older runs only have the count over the whole run, including the warm-up
    and the shutdown."""
    if run.has_tardy_flags:
        w = run.steady[run.steady["id"] != run.special_id]
        steady = int(w["tardy"].sum())
        return {"tardy_steady": steady, "tardy_fraction": steady / (len(w) or 1), "tardy_window": "steady"}
    return {"tardy_steady": np.nan,
            "tardy_fraction": run.tardy[run.tardy.index != run.special_id].sum() / (len(run.workers) or 1),
            "tardy_window": "whole run"}


def run_summary(run, threshold_ns):
    """One row per run, the input of the sweeps."""
    main = main_metric(run)
    spread = spread_per_tag(run) if run.bench.has_spread else None
    rounds = clocksync.steady_rounds(run)
    results = clocksync.round_results(run).sum()
    hop = per_hop_cost(run) if run.bench.is_chain else {}
    shutdown = shutdown_table(run)
    rt = runtime_table(run)
    rt_max = lambda c: rt[c].max() if len(rt) else np.nan  # noqa: E731
    rt_sum = lambda c: int(rt[c].sum()) if len(rt) else np.nan  # noqa: E731
    return {
        "run": run.name,
        **{k: run.meta.get(k) for k in META_KEYS},
        "federates": len(run.ids),
        "missing_federates": " ".join(map(str, run.missing_ids)),
        "measuring_federates": run.workers["id"].nunique(),
        "steady_measurements": len(main),
        "metric": run.bench.metric_label,
        **stats_us(main, "metric", ("p1", "p50", "p99", "max", "mean")),
        **stats_us(run.steady["lag"], "lag"),
        "lag_trend_us_per_s": lag_trend(run),
        "tardy_total": int(run.tardy.sum()),
        **tardy_summary(run),
        **stats_us(spread.loc[spread["steady"], "spread"] if spread is not None else pd.Series(dtype=float),
                   "spread"),
        **stats_us(rounds["error_bound"], "clock_error"),
        **stats_us(rounds["rtt"], "clock_rtt"),
        **{f"rounds_{r}": int(results.get(r, 0)) for r in clocksync.RESULTS},
        "convergence_max_s": clocksync.convergence_time(run, threshold_ns).max(),
        "boot_to_start_max_ms": run.startup["boot_to_start"].max() / 1e6,
        **{f"{k}_us": v / 1e3 for k, v in hop.items()},
        **fan_in(run),
        **rounds_summary(run),
        "shutdown_federates": len(shutdown),
        "shutdown_missing": " ".join(map(str, missing_shutdown(run))),
        "shutdown_inconsistent": int((~shutdown["consistent"].astype(bool)).sum()),
        "shutdown_delay_ms": shutdown_delay(run) / 1e6,
        **stats_us(shutdown["propagation"].astype(float), "shutdown_propagation", ("p50", "max")),
        "runtime_federates": len(rt),
        "drops_total": rt_sum("drops"),
        "negotiated_max_ms": rt_max("negotiated_ms"),
        "cpu_main_max_pct": rt_max("cpu_main_pct"),
        "cpu_idle_min_pct": rt["cpu_idle_pct"].min() if len(rt) else np.nan,
        "coap_retransmissions_total": rt_sum("coap_retransmissions"),
        "coap_failed_total": rt_sum("coap_failed"),
        "coap_dropped_total": rt_sum("coap_dropped"),
        "net_drops_total": rt_sum("net_drops"),
    }
