"""Figures across runs, from the run summaries (one row per run, see metrics.run_summary)."""

import math

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.colors import LinearSegmentedColormap

from ..benchmarks import find_benchmark
from .style import BLUE_RAMP, CHANNEL_COLOR, SERIES, TEXT, legend


def _quantiles(prefix):
    return [(f"{prefix}_p50_us", "p50", "-"), (f"{prefix}_p99_us", "p99", "--")]


# Lines vs. n (T1.1-T1.3, T2.1 TCP vs. CoAP, T2.3): (file name, [(column, label, line style)], y label).
# One line per combination of the parameters that are fixed in a sweep.
VS_N = [
    ("metric", _quantiles("metric"), "{metric} [µs]"),
    ("lag", _quantiles("lag"), "lag [µs]"),
    ("startup", [("boot_to_start_max_ms", "", "-")], "max. boot to start [ms]"),
    ("clock_error", _quantiles("clock_error"), "clock error bound [µs]"),
    ("clock_rtt", _quantiles("clock_rtt"), "clock-sync round-trip time [µs]"),
    ("per_hop", [("per_hop_us", "end-to-end / (n + 1)", "-"), ("per_hop_fit_us", "slope of the fit", "--")],
     "latency per hop [µs]"),
    ("shutdown", [("shutdown_propagation_p50_us", "p50", "-"), ("shutdown_propagation_max_us", "max", "--")],
     "shutdown after first request [µs]"),
    ("spread", _quantiles("spread"), "spread of reactions [µs]"),
    ("tardy", [("tardy_fraction", "", "-")], "tardy inputs per measurement"),
    ("incomplete_rounds", [("incomplete_round_fraction", "", "-")], "incomplete rounds (not within the period)"),
]
# Not the period: it grows with n in T1.3 and T2.3. The clock-sync configuration separates the lines (LatencyChain with
# and without the clock-sync star, 1-s and 2-s clock-sync period).
VS_N_FIXED = ["channel", "native_federates", "clock_sync_star", "clock_sync_period_ms", "after_ms", "maxwait_ms",
              "sender_maxwait_ms", "reply_after_ms", "to_all", "replies"]

# Saturation: lines vs. the period at a fixed n (T2.2)
VS_PERIOD = [
    ("lag", _quantiles("lag"), "lag [µs]"),
    ("lag_trend", [("lag_trend_us_per_s", "", "-")], "lag trend [µs/s]"),
]
VS_PERIOD_FIXED = ["channel", "native_federates", "n", "after_ms", "maxwait_ms", "sender_maxwait_ms", "reply_after_ms", "to_all", "replies"]

# Fan-in (Star with replies, T2.5): lines vs. the sender's maxwait W_s
VS_SENDER_MAXWAIT = [
    ("completeness", [("completeness", "", "-")], "complete aggregates per frame"),
    ("late_replies", [("late_reply_fraction", "", "-")], "late replies per reply"),
    ("aggregate_lag", _quantiles("aggregate_lag"), "lag of the aggregate [µs]"),
    ("metric", _quantiles("metric"), "{metric} [µs]"),  # the chunks leave W_s later: ≈ A - W_s
]
VS_SENDER_MAXWAIT_FIXED = ["channel", "n", "after_ms", "maxwait_ms", "reply_after_ms", "period_ms", "replies"]
# Fan-in with the aggregation window D = reply_after (T2.5 since 2026-12-02): the same lines vs. D
VS_REPLY_AFTER_FIXED = ["channel", "n", "after_ms", "maxwait_ms", "sender_maxwait_ms", "period_ms", "replies"]

# CAL grid: heatmaps of after x maxwait at a fixed channel, n and period (T1.4):
# (file name, column, color bar label, number format)
CAL = [
    ("tardy", "tardy_fraction", "tardy inputs per measurement", "{:.3g}"),
    ("lag_p99", "lag_p99_us", "p99 lag [µs]", "{:.0f}"),
    ("metric_p50", "metric_p50_us", "p50 {metric} [µs]", "{:.0f}"),
]

# Consistency vs. the logical delay (T1.7, only in the experiment report): lines vs. after A
VS_AFTER = [
    ("tardy", [("tardy_fraction", "", "-")], "tardy inputs per measurement"),
    ("metric", _quantiles("metric"), "{metric} [µs]"),
    ("lag", _quantiles("lag"), "lag [µs]"),
]
VS_AFTER_FIXED = ["channel", "n", "maxwait_ms", "sender_maxwait_ms", "period_ms", "to_all", "replies"]

# Clock-sync period at a fixed n (T1.8, with the 1-s run of T1.6): accuracy vs. the load of the grandmaster
VS_SYNC_PERIOD = [
    ("spread", _quantiles("spread"), "spread of reactions [µs]"),
    ("clock_error", _quantiles("clock_error"), "clock error bound [µs]"),
    ("lag", _quantiles("lag"), "lag [µs]"),
    ("cpu", [("cpu_main_max_pct", "", "-")], "max. CPU of the main thread [%]"),
    ("convergence", [("convergence_max_s", "", "-")], "convergence of the last federate [s]"),
]
VS_SYNC_PERIOD_FIXED = ["channel", "native_federates", "n", "period_ms"]

# x -> (figures, fixed parameters), for the experiment report
SWEEPS = {"n": (VS_N, VS_N_FIXED), "period_ms": (VS_PERIOD, VS_PERIOD_FIXED),
          "sender_maxwait_ms": (VS_SENDER_MAXWAIT, VS_SENDER_MAXWAIT_FIXED), "after_ms": (VS_AFTER, VS_AFTER_FIXED),
          "reply_after_ms": (VS_SENDER_MAXWAIT, VS_REPLY_AFTER_FIXED),
          "clock_sync_period_ms": (VS_SYNC_PERIOD, VS_SYNC_PERIOD_FIXED)}

X_LABELS = {"n": "number of federates n (without the special federate)", "period_ms": "period [ms]",
            "sender_maxwait_ms": "maxwait of the sender W_s [ms]", "after_ms": "logical delay after A [ms]",
            "reply_after_ms": "logical delay of the replies D [ms]", "clock_sync_period_ms": "clock-sync period [ms]"}


def plot_sweeps(summary, out):
    """All figures across runs, each with a CSV of its points (the means over repeated runs). out: FigureWriter of
    the sweeps directory."""
    # one set of figures per benchmark and main metric (FullyConnected with to_all measures the round completion time
    # instead of the round trip, so its runs get their own figures)
    for (bench, metric), df in summary.groupby(["benchmark", "metric"]):
        if metric != find_benchmark(bench).metric_label:  # the default metric keeps the plain file names
            bench = f"{bench}_{metric.replace(' ', '_')}"
        for name, ys, ylabel in VS_N:
            if name == "tardy" and not df["tardy_total"].any():
                continue  # no tardy inputs in any run
            if any(column not in df for column, _, _ in ys):
                continue  # not measured for this benchmark (e.g. per hop: only chains)
            lines(df, "n", ys, ylabel.format(metric=metric), VS_N_FIXED, out, f"{bench}_{name}_vs_n")
        for name, ys, ylabel in VS_PERIOD:
            lines(df, "period_ms", ys, ylabel, VS_PERIOD_FIXED, out, f"{bench}_{name}_vs_period", logx=True)
        if "completeness" in df:
            for name, ys, ylabel in VS_SENDER_MAXWAIT:
                lines(df[df["replies"] == True], "sender_maxwait_ms", ys, ylabel.format(metric=metric),  # noqa: E712
                      VS_SENDER_MAXWAIT_FIXED, out, f"{bench}_{name}_vs_sender_maxwait")
        cal_keys = ["channel", "n", "period_ms", "replies", "sender_maxwait_ms"]
        for (channel, n, period, replies, w_s), runs in df.groupby(cal_keys, dropna=False):
            name = (f"{bench}_cal_{channel}_n{n}" + ("" if pd.isna(period) else f"_p{_fmt(period)}ms")
                    + ("_replies" if replies is True else "") + ("" if pd.isna(w_s) else f"_ws{_fmt(w_s)}ms"))
            for suffix, column, label, fmt in CAL:
                heatmap(runs, column, label.format(metric=metric), fmt, out, f"{name}_{suffix}")


def _fmt(v):
    if isinstance(v, (bool, np.bool_)):
        return "yes" if v else "no"
    return "∞" if v == math.inf else f"{v:g}" if isinstance(v, (int, float)) else str(v)


def _line_label(fixed, key, varying):
    """Channel and the fixed parameters that differ between the lines of a figure."""
    parts = [str(key[fixed.index("channel")]).upper()]
    for name, v in zip(fixed, key):
        if name != "channel" and name in varying and not pd.isna(v):
            unit = " ms" if name.endswith("_ms") and v != math.inf else ""
            parts.append(f"{name.removesuffix('_ms')}={_fmt(v)}{unit}")
    return ", ".join(parts)


def sweep_figure(df, x, name, out, file_name, single_points=False):
    """One figure of SWEEPS[x] by its name (e.g. x = "n", name = "metric"); True if it was written. single_points:
    also draw combinations with only one x value, as a point (T2.6: the server grandmaster at one n)."""
    figures, fixed = SWEEPS[x]
    _, ys, ylabel = next(f for f in figures if f[0] == name)
    if any(column not in df for column, _, _ in ys):
        return False
    metric = df["metric"].iloc[0] if len(df) else ""
    return lines(df, x, ys, ylabel.format(metric=metric), fixed, out, file_name, logx=x == "period_ms",
                 single_points=single_points)


def lines(df, x, ys, ylabel, fixed, out, name, logx=False, single_points=False):
    """One line per combination of the fixed parameters with at least two values of x (single_points: at least one).
    Repeated runs (same x) are drawn as dots, and the line connects their means. True if the figure was written."""
    min_x = 1 if single_points else 2
    groups = [(k, g) for k, g in df.dropna(subset=[x]).groupby(fixed, dropna=False) if g[x].nunique() >= min_x]
    varying = {f for j, f in enumerate(fixed) if len({str(k[j]) for k, _ in groups}) > 1}
    fig, ax = plt.subplots()
    plotted = False
    rows = []  # one per line and x: the fixed parameters, x, the number of runs and the mean of every column
    for i, (key, g) in enumerate(groups):
        channel = key[fixed.index("channel")]
        color = CHANNEL_COLOR.get(channel, SERIES[(i + 2) % 8]) if len(groups) <= 2 else SERIES[i % 8]
        label = _line_label(fixed, key, varying)
        means = g.groupby(x)[[c for c, _, _ in ys]].mean()
        means.insert(0, "runs", g.groupby(x).size())
        rows.append(means.reset_index().assign(line=label, **dict(zip(fixed, key))))
        for column, stat, ls in ys:
            values = g[[x, column]].dropna()
            if values.empty:
                continue
            means = values.groupby(x)[column].mean()
            ax.plot(means.index, means, ls=ls, color=color, marker="o", ms=3,
                    label=f"{label}: {stat}" if stat else label)
            if values[x].duplicated().any():
                ax.plot(values[x], values[column], ".", color=color, ms=4, alpha=0.5)
            plotted = True
    if not plotted:
        plt.close(fig)
        return False
    if logx:
        ax.set_xscale("log")
    ax.set_xlabel(X_LABELS.get(x, x))
    ax.set_ylabel(ylabel)
    legend(ax, loc="best")
    out.save(fig, name)
    table = pd.concat(rows, ignore_index=True)
    out.table(table[["line", *fixed, x, *(c for c in table if c not in ["line", *fixed, x])]], name)
    return True


def heatmap(runs, value, label, fmt, out, name):
    """Mean of value per after x maxwait (CAL trade-off); only if after or maxwait has at least two values. True if
    the figure was written."""
    grid = runs.pivot_table(index="maxwait_ms", columns="after_ms", values=value, aggfunc="mean")
    if grid.shape[0] < 2 and grid.shape[1] < 2:
        return False
    v = grid.to_numpy(float)
    fig, ax = plt.subplots(figsize=(1.2 + 0.9 * v.shape[1], 0.9 + 0.55 * v.shape[0]))
    im = ax.imshow(v, cmap=LinearSegmentedColormap.from_list("blue", BLUE_RAMP), aspect="auto", origin="lower")
    ax.grid(False)
    ax.set_xticks(range(v.shape[1]), [_fmt(a) for a in grid.columns])
    ax.set_yticks(range(v.shape[0]), [_fmt(w) for w in grid.index])
    ax.set_xlabel("after [ms]")
    ax.set_ylabel("maxwait [ms]")
    lo, hi = np.nanmin(v), np.nanmax(v)
    for (i, j), cell in np.ndenumerate(v):
        if not np.isnan(cell):
            dark = hi > lo and (cell - lo) / (hi - lo) > 0.55  # white text on dark cells
            ax.text(j, i, fmt.format(cell), ha="center", va="center", fontsize=8, color="white" if dark else TEXT)
    fig.colorbar(im, ax=ax, label=label)
    out.save(fig, name)
    g = runs.groupby(["maxwait_ms", "after_ms"])[value]
    out.table(pd.DataFrame({"runs": g.size(), value: g.mean()}).reset_index(), name)
    return True
