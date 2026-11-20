"""One consistent look for all thesis figures, and the building blocks the figures share.

Colors: reference palette of the dataviz guidelines (light mode, for print). Categorical colors are assigned in a
fixed order and follow the entity (CoAP is always blue, TCP always orange).
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from ..results import NS_PER_S  # noqa: E402

SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
CHANNEL_COLOR = {"coap": SERIES[0], "tcp": SERIES[1]}
BLUE_RAMP = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]
TEXT, MUTED, GRID = "#262625", "#6b6a64", "#d9d8d2"
WIDTH = 5.9  # inches, about \textwidth of the thesis

plt.rcParams.update({
    "figure.figsize": (WIDTH, 2.9),
    "figure.constrained_layout.use": True,
    "font.size": 9,
    "axes.titlesize": 9,
    "axes.labelsize": 9,
    "legend.fontsize": 8,
    "xtick.labelsize": 8,
    "ytick.labelsize": 8,
    "axes.edgecolor": MUTED,
    "axes.labelcolor": TEXT,
    "xtick.color": MUTED,
    "ytick.color": MUTED,
    "text.color": TEXT,
    "axes.grid": True,
    "grid.color": GRID,
    "grid.linewidth": 0.6,
    "axes.axisbelow": True,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "lines.linewidth": 1.5,
    "legend.frameon": False,
    "svg.fonttype": "none",  # keep text as text (LaTeX/Inkscape can typeset it)
})


class FigureWriter:
    """Saves figures into one directory in one format, and the data derived for them as CSV (same name)."""

    def __init__(self, directory, fmt="svg"):
        self.directory = Path(directory)
        self.fmt = fmt

    def save(self, fig, name):
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{name}.{self.fmt}"
        fig.savefig(path)
        plt.close(fig)
        print(f"  {path}")

    def table(self, df, name):
        """Writes <name>.csv (times in the unit of the column suffix, e.g. _us)."""
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{name}.csv"
        df.to_csv(path, index=False, float_format="%.6g")
        print(f"  {path}")


def unit(values_ns):
    """Display unit for ns values, chosen by their magnitude: (divisor, label)."""
    v = np.abs(np.asarray(values_ns, float))
    v = v[~np.isnan(v)]
    m = np.percentile(v, 90) if len(v) else 0
    return next(((d, u) for d, u in ((1e6, "ms"), (1e3, "µs")) if m >= d), (1, "ns"))


def legend(ax, **kw):
    """A legend, only if something is labeled."""
    if ax.get_legend_handles_labels()[0]:
        ax.legend(**kw)


BOX_STATS = ["p1", "p25", "p50", "p75", "p99", "max"]


def box_table(groups, x_name="x"):
    """Statistics of the boxes (see boxes) in µs of ns values: one row per x with the count. groups: {x: values}."""
    rows = []
    for x, values in groups.items():
        v = np.asarray(values, float) / 1e3
        if len(v):
            q = [*np.percentile(v, [1, 25, 50, 75, 99]), v.max()]
            rows.append({x_name: x, "count": len(v), **{f"{s}_us": val for s, val in zip(BOX_STATS, q)}})
    return pd.DataFrame(rows, columns=[x_name, "count", *(f"{s}_us" for s in BOX_STATS)])


def boxes(ax, groups, div=1.0, color=SERIES[0]):
    """One box per x: p25-p75 with the median, whiskers p1-p99 and the maximum as a dot. groups: {x: values} (ns).
    Unlike classic box plots (whiskers 1.5 IQR, fliers), this stays readable for any number of federates. Returns
    the statistics (box_table)."""
    table = box_table(groups)
    if table.empty:
        return table
    xs = list(table["x"])
    v = table[[f"{s}_us" for s in BOX_STATS]].to_numpy() * 1e3 / div
    box_stats = [{"whislo": p1, "q1": q1, "med": med, "q3": q3, "whishi": p99, "fliers": []}
                 for p1, q1, med, q3, p99, _ in v]
    maxima = v[:, -1]
    line = {"color": color, "linewidth": 0.8}
    ax.bxp(box_stats, positions=xs, widths=0.6 if len(xs) < 40 else 0.8, showfliers=False, patch_artist=True,
           manage_ticks=False, boxprops={"facecolor": color, "edgecolor": color, "linewidth": 0.8},
           medianprops={"color": "white", "linewidth": 1.0}, whiskerprops=line, capprops=line)
    ax.plot(xs, maxima, "o", ms=2.5, color=MUTED, label="max")
    return table


def ecdf(ax, values, div=1.0, **kw):
    """Empirical cumulative distribution."""
    v = np.sort(np.asarray(values, float)) / div
    if len(v):
        ax.plot(v, np.arange(1, len(v) + 1) / len(v), drawstyle="steps-post", **kw)


def shade_warmup(ax, run):
    """Marks the warm-up, which the statistics exclude, on a time axis (s since the start)."""
    ax.axvspan(0, (run.warmup_end - run.start) / NS_PER_S, color=GRID, alpha=0.5, lw=0)


def federate_label(run):
    return "hop (forwarder position along the chain + 1)" if run.bench.is_chain else "federate (bank index)"
