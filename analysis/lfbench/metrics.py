"""Statistics of a run: the main metric, per-tag aggregates, the spread across federates and the summary tables."""

from functools import cache

import numpy as np
import pandas as pd

from . import clocksync
from .results import NS_PER_S
from .shutdown import missing_shutdown, shutdown_delay, shutdown_table

META_KEYS = ["experiment", "benchmark", "n", "channel", "after_ms", "maxwait_ms", "sender_maxwait_ms", "period_ms", "to_all",
             "replies", "label"]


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
        "completeness": agg["steady"].sum() / steady_frames if steady_frames else np.nan,
        "late_replies": late,
        "late_reply_fraction": late / (frames * run.meta["n"]) if frames else np.nan,
        **stats_us(agg.loc[agg["steady"], "latency"], "aggregate_rtt"),
        **stats_us(agg.loc[agg["steady"], "lag"], "aggregate_lag"),
    }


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
    t["bank_index"] = run.bank_index(t.index)
    t["special"] = t.index == run.special_id
    t["measurements"] = run.measurements.groupby("id").size()
    t["steady_measurements"] = steady.size()
    t = t.fillna({"measurements": 0, "steady_measurements": 0})
    t = t.assign(**stats_us(steady["latency"], "latency"), **stats_us(steady["lag"], "lag"))
    t["tardy_count"] = run.tardy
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
    if not run.shutdown.empty:
        s = shutdown_table(run)
        t["shutdown"] = t.index.isin(s.index)
        t["shutdown_consistent"] = s["consistent"]
        t["shutdown_requested"] = s["requested"]
        t["shutdown_propagation_us"] = s["propagation"] / 1e3
        t["shutdown_lag_us"] = s["shutdown_lag"] / 1e3
    return t.reset_index()


def run_summary(run, threshold_ns):
    """One row per run, the input of the sweeps."""
    main = main_metric(run)
    spread = spread_per_tag(run) if run.bench.has_spread else None
    rounds = clocksync.steady_rounds(run)
    results = clocksync.round_results(run).sum()
    hop = per_hop_cost(run) if run.bench.is_chain else {}
    shutdown = shutdown_table(run)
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
        # late inputs of the non-special federates per measurement; the count covers the whole run, including the
        # warm-up (late inputs of the special federate, e.g. replies of a fan-in, are in fan_in)
        "tardy_fraction": run.tardy[run.tardy.index != run.special_id].sum() / (len(run.workers) or 1),
        **stats_us(spread.loc[spread["steady"], "spread"] if spread is not None else pd.Series(dtype=float),
                   "spread"),
        **stats_us(rounds["error_bound"], "clock_error"),
        **stats_us(rounds["rtt"], "clock_rtt"),
        **{f"rounds_{r}": int(results.get(r, 0)) for r in clocksync.RESULTS},
        "convergence_max_s": clocksync.convergence_time(run, threshold_ns).max(),
        "boot_to_start_max_ms": run.startup["boot_to_start"].max() / 1e6,
        **{f"{k}_us": v / 1e3 for k, v in hop.items()},
        **fan_in(run),
        "shutdown_federates": len(shutdown),
        "shutdown_missing": " ".join(map(str, missing_shutdown(run))),
        "shutdown_inconsistent": int((~shutdown["consistent"].astype(bool)).sum()),
        "shutdown_delay_ms": shutdown_delay(run) / 1e6,
        **stats_us(shutdown["propagation"].astype(float), "shutdown_propagation", ("p50", "max")),
    }
