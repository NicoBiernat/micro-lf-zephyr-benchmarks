"""Figures of one run."""

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from .. import clocksync
from ..metrics import (aggregates, fan_in, has_fan_in, hop_latency, main_federates, main_metric, per_hop_cost,
                       per_tag, spread_per_tag)
from ..results import NS_PER_S
from ..shutdown import missing_shutdown, shutdown_table
from .style import (BLUE_RAMP, MUTED, SERIES, WIDTH, boxes, ecdf, federate_label, legend, shade_warmup, unit)


def plot_run(run, out, threshold_ns):
    """All figures of a run, each with a CSV of the data derived for it (not for distributions of raw samples, e.g.
    the CDFs, or for values that are in federates.csv, e.g. startup and shutdown). out: FigureWriter of the run
    directory."""
    per_federate(run, out, "latency")
    per_federate(run, out, "lag")
    main_metric_cdf(run, out)
    timeseries(run, out)
    if run.bench.has_spread:
        spread(run, out)
    if has_fan_in(run):
        fan_in_figure(run, out)
    clock_offset(run, out, threshold_ns)
    clock_error_per_federate(run, out)
    clock_error_vs_hops(run, out)
    clock_rtt(run, out)
    clock_drift(run, out)
    startup(run, out)
    shutdown(run, out)
    tardy(run, out)


def per_federate(run, out, column):
    """Distribution of latency or lag per federate. For a chain, the latency is shown per hop, with the source's
    end-to-end latency as the last hop."""
    workers = run.steady[run.steady["id"] != run.special_id]
    groups = {x: g[column] for x, g in workers.groupby("x")}
    chain_latency = run.bench.is_chain and column == "latency"
    source = run.steady[run.steady["id"] == run.special_id]
    if chain_latency and groups and len(source):
        groups[run.meta["n"] + 1] = source["latency"]  # back at the source: n + 1 hops
    if not groups:
        return
    div, u = unit(pd.concat(groups.values()))
    fig, ax = plt.subplots()
    table = boxes(ax, groups, div)
    ids = workers.groupby("x")["id"].first()
    if chain_latency and len(source):
        ids[run.meta["n"] + 1] = run.special_id
    table.insert(1, "id", table["x"].map(ids))
    ax.set_xlabel(federate_label(run))
    label = run.bench.metric_label if column == "latency" and not run.bench.is_chain else column
    ax.set_ylabel(f"{label} [{u}]")
    if chain_latency:
        ax.set_title("latency up to each hop (last: back at the source = end-to-end)", loc="left")
        fit = per_hop_cost(run)
        if not np.isnan(fit["per_hop_fit"]):
            hops = hop_latency(run).index
            ax.plot(hops, (fit["per_hop_fit_intercept"] + fit["per_hop_fit"] * hops) / div, color=SERIES[1], lw=0.8,
                    label=f"fit of the medians: {fit['per_hop_fit'] / 1e3:.0f} µs per hop")
            table["fit_us"] = (fit["per_hop_fit_intercept"] + fit["per_hop_fit"] * table["x"]) / 1e3
    legend(ax, loc="upper left")
    out.save(fig, f"{column}_per_federate")
    out.table(table.rename(columns={"x": "hop" if run.bench.is_chain else "bank_index"}), f"{column}_per_federate")


def main_metric_cdf(run, out):
    values = main_metric(run)
    if values.empty:
        return
    div, u = unit(values)
    fig, ax = plt.subplots(figsize=(WIDTH, 2.4))
    ecdf(ax, values, div, color=SERIES[0])
    ax.set_xlabel(f"{run.bench.metric_label} [{u}]")
    ax.set_ylabel("fraction of measurements")
    ax.set_ylim(0, 1.02)
    out.save(fig, "main_metric_cdf")


def timeseries(run, out):
    """Main metric and lag over the whole run (median and maximum across federates per tag), to see the warm-up and
    whether the run is stable or saturated."""
    src = main_federates(run)
    if src.empty:
        return
    many = src["id"].nunique() > 1
    fig, axes = plt.subplots(2, 1, figsize=(WIDTH, 3.8), sharex=True)
    table = None
    for ax, column, label, name in zip(axes, (run.bench.metric, "lag"), (run.bench.metric_label, "lag"),
                                       ("metric", "lag")):
        tags = per_tag(src, column)
        stats = (tags[["median", "max"]] / 1e3).add_prefix(f"{name}_").add_suffix("_us")
        table = tags[["t"]].join(stats) if table is None else table.join(stats)
        div, u = unit(tags[["median", "max"]].to_numpy().ravel())
        if many:
            ax.plot(tags["t"], tags["max"] / div, color=SERIES[1], lw=0.8, label="max over federates")
        ax.plot(tags["t"], tags["median"] / div, color=SERIES[0], lw=0.8,
                label="median over federates" if many else None)
        legend(ax, loc="upper right", ncols=2)
        ax.set_ylabel(f"{label} [{u}]")
        shade_warmup(ax, run)
    axes[-1].set_xlabel("time since federation start [s] (shaded: warm-up, excluded from the statistics)")
    out.save(fig, "timeseries")
    table.insert(1, "steady", table.index >= run.warmup_end)
    out.table(table.reset_index(), "timeseries")  # logical (ns), t (s since the start), median and max per tag


def spread(run, out):
    """Simultaneity: spread of the reactions at the same logical time, with its clock-sync uncertainty."""
    sp = spread_per_tag(run)
    if sp is None or sp.empty:
        return
    div, u = unit(sp["spread"])
    has_bound = sp["bound"].notna().any()
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(WIDTH, 2.6), width_ratios=[2, 1])
    if has_bound:
        ax1.fill_between(sp["t"], (sp["spread"] - sp["bound"]).clip(lower=0) / div, (sp["spread"] + sp["bound"]) / div,
                         color=BLUE_RAMP[1], lw=0, step="mid", label="± clock-sync error bound")
    ax1.plot(sp["t"], sp["spread"] / div, color=SERIES[0], lw=0.8, label="measured spread")
    shade_warmup(ax1, run)
    ax1.set_xlabel("time since federation start [s]")
    ax1.set_ylabel(f"spread of reactions [{u}]")
    legend(ax1, loc="upper right")

    steady = sp[sp["steady"]]
    ecdf(ax2, steady["spread"], div, color=SERIES[0], label="measured")
    if has_bound:
        ecdf(ax2, steady["spread"] + steady["bound"], div, color=SERIES[1], label="upper bound")
    legend(ax2, loc="lower right")
    ax2.set_xlabel(f"spread [{u}]")
    ax2.set_ylabel("fraction of tags")
    ax2.set_ylim(0, 1.02)
    out.save(fig, "spread")
    out.table(sp.assign(spread=sp["spread"] / 1e3, bound=sp["bound"] / 1e3)
              .rename(columns={"spread": "spread_us", "bound": "bound_us"}).reset_index(), "spread")


def fan_in_figure(run, out):
    """Fan-in (Star with replies): round trip and lag of the complete aggregates at the sender (one panel each, their
    scales differ: the round trip is about A - W_s)."""
    agg = aggregates(run)
    agg = agg[agg["steady"]]
    f = fan_in(run)
    fig, axes = plt.subplots(1, 2, figsize=(WIDTH, 2.4), sharey=True)
    for ax, column, label, color in zip(axes, ("latency", "lag"), ("round trip: send to complete aggregate",
                                                                   "lag of the aggregate"), SERIES):
        if len(agg):
            div, u = unit(agg[column])
            ecdf(ax, agg[column], div, color=color)
            ax.set_xlabel(f"{label} [{u}]")
    axes[0].set_ylabel("fraction of aggregates")
    axes[0].set_ylim(0, 1.02)
    fig.suptitle(f"complete aggregates: {f['completeness']:.1%} of the frames, late replies: {f['late_replies']} "
                 f"({f['late_reply_fraction']:.1%} of all replies)", x=0.01, ha="left", fontsize=9)
    out.save(fig, "fan_in")


def clock_offset(run, out, threshold_ns):
    """Measured offset to the master over time (convergence)."""
    rounds = clocksync.valid_rounds(run)
    if rounds.empty:
        return
    clock_rounds_table(run, out)
    many = rounds["id"].nunique() > 8  # then one color, no legend
    fig, ax = plt.subplots()
    converged = clocksync.convergence_time(run, threshold_ns)
    for i, (fid, r) in enumerate(rounds.groupby("id")):
        color = SERIES[0 if many else i % len(SERIES)]
        t = (r["synced_time"] - run.start) / NS_PER_S
        ax.plot(t, r["offset"] / 1e3, lw=0.8, alpha=0.6 if many else 1, color=color,
                label=None if many else f"id {fid}")
        if not many:
            floor = clocksync.noise_floor(r, threshold_ns) / 1e3
            for sign in (1, -1):
                ax.plot(t, sign * floor, lw=0.6, ls="--", color=color, alpha=0.6)
            if fid in converged.index and not np.isnan(converged[fid]):
                ax.axvline(converged[fid], lw=0.6, ls=":", color=color)
    ax.set_yscale("symlog", linthresh=threshold_ns / 1e3)
    ax.set_xlabel("time since federation start [s]")
    ax.set_ylabel("offset to master [µs]")
    ax.set_title("dashed: noise floor ±max(rtt/2, " + f"{threshold_ns / 1e3:g} µs), dotted: converged"
                 + (" (per federate)" if not many else ""), loc="left")
    legend(ax, loc="upper right", ncols=4)
    out.save(fig, "clock_offset")


def clock_rounds_table(run, out):
    """clock_rounds.csv: the valid rounds of all federates with their position, time since the start, hops to the
    grandmaster, the growth of the error bound until the next round (drift, see clocksync) and whether the round is
    after the warm-up."""
    r = clocksync.bound_growth(run)
    out.table(pd.DataFrame({
        "id": r["id"],
        "bank_index": run.bank_index(r["id"]),
        "seq": r["seq"],
        "result": r["result"],
        "hops": r["priority"],
        "t": (r["synced_time"] - run.start) / NS_PER_S,
        "steady": r["synced_time"] >= run.warmup_end,
        "offset_us": r["offset"] / 1e3,
        "rtt_us": r["rtt"] / 1e3,
        "error_bound_us": r["error_bound"] / 1e3,
        "bound_growth_ppm": r["growth"] * 1e6,
    }).sort_values(["id", "t"]), "clock_rounds")


def clock_error_per_federate(run, out):
    rounds = clocksync.steady_rounds(run)
    if rounds.empty:
        return
    div, u = unit(rounds["error_bound"])
    fig, ax = plt.subplots()
    table = boxes(ax, {run.x(fid): r["error_bound"] for fid, r in rounds.groupby("id")}, div)
    ax.set_xlabel(federate_label(run))
    ax.set_ylabel(f"error bound |offset| + rtt/2 [{u}]")
    legend(ax, loc="upper left")
    out.save(fig, "clock_error_per_federate")
    out.table(_with_ids(run, table), "clock_error_per_federate")


def clock_error_vs_hops(run, out):
    """Error bound per hop count, and its sum along the path to the grandmaster. The sum assumes that the master of a
    federate is one hop closer to the grandmaster (true for the chain and the star)."""
    rounds = clocksync.steady_rounds(run)
    rounds = rounds.assign(hops=rounds["id"].map(clocksync.hops(run)))
    groups = {h: r["error_bound"] for h, r in rounds.groupby("hops")}
    if len(groups) < 2:
        return
    div, u = unit(rounds["error_bound"])
    hops = list(groups)
    fig, ax = plt.subplots()
    table = boxes(ax, groups, div).rename(columns={"x": "hops"})
    for q, ls, marker, label in ((0.5, "-", "o", "sum of medians along the path"),
                                 (0.99, "--", None, "sum of p99 along the path")):
        path = np.cumsum([g.quantile(q) for g in groups.values()])
        ax.plot(hops, path / div, color=SERIES[1], ls=ls, marker=marker, ms=3, label=label)
        table[f"path_p{q * 100:.0f}_us"] = path / 1e3
    ax.set_xlabel("hops to the grandmaster")
    ax.set_ylabel(f"error bound [{u}]")
    legend(ax, loc="upper left")
    out.save(fig, "clock_error_vs_hops")
    out.table(table, "clock_error_vs_hops")


def clock_rtt(run, out):
    """Round-trip time of the clock-sync exchanges per federate (network + runtime, independent of the clocks)."""
    rounds = clocksync.steady_rounds(run)
    if rounds.empty:
        return
    div, u = unit(rounds["rtt"])
    fig, ax = plt.subplots()
    table = boxes(ax, {run.x(fid): r["rtt"] for fid, r in rounds.groupby("id")}, div)
    ax.set_xlabel(federate_label(run))
    ax.set_ylabel(f"clock-sync round-trip time [{u}]")
    legend(ax, loc="upper left")
    out.save(fig, "clock_rtt")
    out.table(_with_ids(run, table), "clock_rtt")


def _with_ids(run, table):
    """A box table per federate (x = run.x of its id) with the id, x named hop (chain) or bank_index."""
    ids = pd.Series(run.ids, index=run.x(pd.Index(run.ids)))
    ids = ids[~ids.index.duplicated()]
    table.insert(1, "id", table["x"].map(ids))
    return table.rename(columns={"x": "hop" if run.bench.is_chain else "bank_index"})


def clock_drift(run, out):
    ppm = clocksync.drift_ppm(run).dropna()
    if ppm.empty:
        return
    fig, ax = plt.subplots(figsize=(WIDTH, 2.3))
    ax.plot(run.bank_index(ppm.index), ppm, "o", ms=4, color=SERIES[0])
    ax.axhline(0, color=MUTED, lw=0.8)
    ax.set_xlabel("federate (bank index)")
    ax.set_ylabel("clock correction [ppm]")
    out.save(fig, "clock_drift")


def startup(run, out):
    """Time from boot to the start of the federation, and the lag of the startup reaction."""
    s = run.startup
    if s.empty:
        return
    x = run.bank_index(s.index)
    fig, axes = plt.subplots(2, 1, figsize=(WIDTH, 3.6), sharex=True)
    for ax, column, label in zip(axes, ("boot_to_start", "startup_lag"), ("boot to start", "lag at startup")):
        div, u = unit(s[column])
        ax.plot(x, s[column] / div, "o", ms=4, color=SERIES[0])
        if run.special_id in s.index:
            ax.plot(run.bank_index(run.special_id), s.loc[run.special_id, column] / div, "o", ms=6, mfc="none",
                    color=SERIES[1], label="special federate")
        legend(ax, loc="best")
        ax.set_ylabel(f"{label} [{u}]")
    axes[-1].set_xlabel("federate (bank index, -1 = special federate)" if run.special_id is not None
                        else "federate (bank index)")
    out.save(fig, "startup")


def shutdown(run, out):
    """Physical time from the first shutdown request to the shutdown reaction of each federate. Federates that shut
    down at another tag than the majority are marked, federates without a shutdown record are listed."""
    s = shutdown_table(run)
    if s.empty or not s["requested"].any():
        return
    x = run.bank_index(s.index)
    div, u = unit(s["propagation"].astype(float))
    fig, ax = plt.subplots(figsize=(WIDTH, 2.4))
    ax.plot(x, s["propagation"].astype(float) / div, "o", ms=4, color=SERIES[0], label="federate")
    for mask, marker, color, label in ((s["requested"], "s", SERIES[1], "requested the shutdown"),
                                       (~s["consistent"], "o", SERIES[7], "shut down at another tag")):
        if mask.any():
            ax.plot(x[mask], s.loc[mask, "propagation"].astype(float) / div, marker, ms=8, mfc="none", mew=1.2,
                    color=color, label=label)
    missing = missing_shutdown(run)
    if missing:
        ax.set_title(f"no shutdown record: bank index {', '.join(map(str, run.bank_index(pd.Index(missing))))}",
                     loc="left")
    ax.set_xlabel("federate (bank index, -1 = special federate)" if run.special_id is not None
                  else "federate (bank index)")
    ax.set_ylabel(f"shutdown after first request [{u}]")
    legend(ax, loc="best")
    out.save(fig, "shutdown")


def tardy(run, out):
    if not run.tardy.any():
        return
    fig, ax = plt.subplots(figsize=(WIDTH, 2.3))
    ax.bar(run.bank_index(run.tardy.index), run.tardy, color=SERIES[0], width=0.8)
    ax.set_xlabel("federate (bank index)")
    ax.set_ylabel("tardy inputs")
    out.save(fig, "tardy")
