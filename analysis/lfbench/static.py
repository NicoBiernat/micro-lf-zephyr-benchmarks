"""Static measurements of the firmware (T1.5): memory and build time per configuration, from the build directories of
build_benchmark.sh (builds/<name>/build.json and ram_symbols.tsv). No hardware runs needed.

build_benchmark.sh records per federate (build.json, federates[].memory): FLASH and RAM used as the linker counts them,
the region sizes, the build time and, for a configuration that does not fit, the bytes of the overflow. Configurations
built before this was recorded only give the build time (from the modification times of the binaries).
"""

import json
import math
import re
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from .benchmarks import find_benchmark
from .plots.style import SERIES, legend

# RAM symbols by purpose (first match wins; ram_symbols.tsv of the federate with the most RAM)
GROUPS = [
    ("thread stacks", lambda s, sec: "stack" in s),
    ("LF program (reactors, connections, channels)", lambda s, sec: s in ("main_reactor", "lf_environment")),
    ("LF event and reaction queues", lambda s, sec: re.fullmatch(r"Main_\w*Queue", s) is not None),
    ("benchmark recording", lambda s, sec: s in ("latencies", "logical", "physical", "tardiness", "clock_sync_records",
                                                 "runtime_record", "shutdown_record", "runtime_cycles_at_startup")),
    ("log buffer", lambda s, sec: s in ("buf32", "output_buf", "log_buf", "log_buffer") or s.startswith("log_")),
    ("network (buffers, packets, ARP, sockets, CoAP)",
     lambda s, sec: re.match(r"(_?net_|_k_mem_slab_buf_|arp_|contexts$|conns$|w5500|rx_classes$|ipv4_|fdtable$|efds$|"
                             r"tx_bufs$|rx_bufs$|coap_|lf_coap_|_k_thread_obj_coap|mgmt_)", s) is not None
     or sec.startswith("net_")),
]
OTHER = "kernel, drivers, libc, other"
SERIES_KEYS = ["program", "channel", "coap_send_queue", "coap_stats", "logging"]  # one line per combination


def find_builds(paths):
    """Build directories (with build.json) below the given paths."""
    found = []
    for p in map(Path, paths):
        found += [b.parent for b in sorted(p.rglob("build.json"))]
    return found


def _bin_times(directory, ids):
    """Build time per federate from the modification times of the binaries (older builds without memory records):
    the time between two consecutive binaries; the first federate of a configuration is unknown."""
    times = sorted((directory / f"{i}.bin").stat().st_mtime for i in ids if (directory / f"{i}.bin").exists())
    return list(np.diff(times))


def load_build(directory):
    info = json.loads((directory / "build.json").read_text())
    feds = [f for f in info.get("federates", []) if f.get("platform", "zephyr") == "zephyr"]
    mem = pd.DataFrame([{"id": f["id"], **f.get("memory", {})} for f in feds]) if feds else pd.DataFrame()
    bench = find_benchmark(info.get("program", directory.name))
    config = info.get("config", {})
    row = {
        "build": info.get("name", directory.name),
        "experiment": info.get("experiment", ""),
        "program": info.get("program", bench.name),
        "channel": info.get("channel"),
        "n": len(info.get("federates", [])) - (1 if bench.has_special else 0),
        "federates": len(feds),
        "max_peers": info.get("max_peers"),
        "coap_send_queue": config.get("coap_send_queue", 4),
        "coap_stats": config.get("coap_stats", True),  # not recorded before 2026-12-04: on then
        "logging": config.get("logging"),
        "built": info.get("built"),
    }
    if "ram" in mem:
        fits = mem["fits"] if "fits" in mem else pd.Series(True, index=mem.index)
        row.update({
            "fits": bool(fits.fillna(True).all()),
            "ram_max": mem["ram"].max(), "ram_median": mem["ram"].median(),
            "ram_size": mem["ram_size"].max() if "ram_size" in mem else math.nan,
            "ram_overflow": mem["ram_overflow"].max() if "ram_overflow" in mem else math.nan,
            "flash_max": mem["flash"].max() if "flash" in mem else math.nan,
            "flash_size": mem["flash_size"].max() if "flash_size" in mem else math.nan,
        })
    if "build_s" in mem and mem["build_s"].notna().any():
        times = mem["build_s"].dropna()
    else:
        times = pd.Series(_bin_times(directory, [f["id"] for f in feds]), dtype=float)
    row.update({"built_federates": len(times), "build_s_median": times.median() if len(times) else math.nan,
                "build_s_total": times.median() * len(feds) if len(times) else math.nan})
    row["ram_groups"] = ram_groups(directory)
    return row


def ram_groups(directory):
    """Bytes per GROUPS entry of the RAM symbols (ram_symbols.tsv), {} if not recorded."""
    path = directory / "ram_symbols.tsv"
    if not path.exists():
        return {}
    sym = pd.read_csv(path, sep="\t", comment="#")
    groups = {}
    for r in sym.itertuples():
        name = next((g for g, match in GROUPS if match(r.symbol, str(r.section))), OTHER)
        groups[name] = groups.get(name, 0) + r.size
    return groups


def load_builds(paths):
    rows = [load_build(d) for d in find_builds(paths)]
    return pd.DataFrame(rows)


def _series_label(key):
    program, channel, queue, stats, logging = key
    return (f"{program}, {str(channel).upper()}, send queue {queue}" + ("" if stats else ", no CoAP stats")
            + (f", logging {logging}" if logging and logging != "OFF" else ""))


def fits_per_series(df):
    """Per series (SERIES_KEYS): linear fit of the RAM of the largest federate vs. its number of peers, the RAM per
    peer (slope), the fixed part (intercept) and the largest number of peers that fits: from the fit, and from the
    smallest configuration that overflowed (its peers minus the overflow / RAM per peer)."""
    rows = []
    if "ram_max" not in df:
        return pd.DataFrame()
    for key, g in df.dropna(subset=["ram_max", "max_peers"]).groupby(SERIES_KEYS, dropna=False):
        ok = g[g["fits"]]
        row = dict(zip(SERIES_KEYS, key), series=_series_label(key), configurations=len(g),
                   fitting=len(ok), largest_fitting_peers=ok["max_peers"].max() if len(ok) else math.nan)
        size = g["ram_size"].max()
        if ok["max_peers"].nunique() >= 2:
            slope, intercept = np.polyfit(ok["max_peers"].astype(float), ok["ram_max"].astype(float), 1)
            resid = ok["ram_max"] - (slope * ok["max_peers"] + intercept)
            row.update(ram_per_peer=slope, ram_fixed=intercept, fit_max_abs_error=resid.abs().max(),
                       max_peers_fit=math.floor((size - intercept) / slope) if slope > 0 else math.nan)
            over = g[~g["fits"]].sort_values("max_peers")
            if len(over) and slope > 0:
                first = over.iloc[0]
                row.update(smallest_overflowing_peers=first["max_peers"], overflow_bytes=first["ram_overflow"],
                           max_peers_from_overflow=int(first["max_peers"] - math.ceil(first["ram_overflow"] / slope)))
        rows.append(row)
    return pd.DataFrame(rows)


def plot_ram(df, fits, out):
    """RAM of the largest federate vs. its peers, one line (fit) per series; overflowing configurations above the
    RAM size (size + overflow)."""
    if "ram_max" not in df or df["ram_max"].isna().all():
        return False
    fig, ax = plt.subplots()
    size = df["ram_size"].max()
    for i, (key, g) in enumerate(df.dropna(subset=["ram_max", "max_peers"]).groupby(SERIES_KEYS, dropna=False)):
        color = SERIES[i % len(SERIES)]
        ok, over = g[g["fits"]], g[~g["fits"]]
        ax.plot(ok["max_peers"], ok["ram_max"] / 1024, "o", color=color, ms=4, label=_series_label(key))
        ax.plot(over["max_peers"], over["ram_max"] / 1024, "x", color=color, ms=6)
        f = fits[fits["series"] == _series_label(key)]
        if len(f) and not math.isnan(f.iloc[0].get("ram_per_peer", math.nan)):
            r = f.iloc[0]
            x = np.array([0, max(g["max_peers"].max(), r["max_peers_fit"])])
            ax.plot(x, (r["ram_per_peer"] * x + r["ram_fixed"]) / 1024, "--", color=color, lw=1,
                    label=f"fit: {r['ram_fixed'] / 1024:.0f} KiB + {r['ram_per_peer']:.0f} B/peer → ≤ "
                          f"{r['max_peers_fit']:.0f} peers")
    if not math.isnan(size):
        ax.axhline(size / 1024, color="0.3", lw=0.8)
        ax.text(0, size / 1024, f" RAM {size / 1024:.0f} KiB", va="bottom", fontsize=8)
    ax.set_xlabel("peers of the largest federate (network channels)")
    ax.set_ylabel("RAM used [KiB]")
    legend(ax, loc="lower right")
    out.save(fig, "T1.5_ram_vs_peers")
    out.table(df.drop(columns=["ram_groups"]), "T1.5_ram_vs_peers")
    return True


def plot_breakdown(df, out):
    """RAM of the largest federate by purpose (GROUPS), one bar per configuration with symbols."""
    d = df[df["ram_groups"].map(bool)].sort_values(SERIES_KEYS[:3] + ["max_peers"])
    if d.empty:
        return False
    names = [g for g, _ in GROUPS] + [OTHER]
    table = pd.DataFrame([{g: r.ram_groups.get(g, 0) for g in names} for r in d.itertuples()], index=d["build"])
    # the symbols do not cover alignment gaps and unnamed data: the rest of the linker's RAM figure is "other"
    table[OTHER] += (d.set_index("build")["ram_max"] - table.sum(axis=1)).clip(lower=0)
    fig, ax = plt.subplots(figsize=(5.9, 0.6 + 0.28 * len(table)))
    left = np.zeros(len(table))
    for i, g in enumerate(names):
        ax.barh(range(len(table)), table[g] / 1024, left=left, color=SERIES[i % len(SERIES)], label=g)
        left += table[g].to_numpy() / 1024
    labels = [f"{r.program} {str(r.channel).upper()} peers={r.max_peers} q={r.coap_send_queue}"
              + ("" if r.coap_stats else " no-stats") for r in d.itertuples()]
    ax.set_yticks(range(len(table)), labels, fontsize=7)
    ax.set_xlabel("RAM [KiB]")
    if d["ram_size"].notna().any():
        ax.axvline(d["ram_size"].max() / 1024, color="0.3", lw=0.8)
    legend(ax, loc="lower right", fontsize=7)
    out.save(fig, "T1.5_ram_breakdown")
    out.table(table.reset_index(), "T1.5_ram_breakdown")
    return True


def plot_build_time(df, out):
    d = df.dropna(subset=["build_s_total"])
    if d.empty:
        return False
    fig, ax = plt.subplots()
    for i, (program, g) in enumerate(d.groupby("program")):
        ax.plot(g["federates"], g["build_s_total"] / 60, "o", color=SERIES[i % len(SERIES)], ms=4, label=program)
    ax.set_xlabel("federates (Zephyr firmware images)")
    ax.set_ylabel("build time [min] (median per federate × federates)")
    legend(ax, loc="upper left")
    out.save(fig, "T1.5_build_time")
    return True


def _fmt(v, digits=0):
    return "–" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:,.{digits}f}"


def write_static(paths, out, figures):
    """T1.5 section (markdown lines) and its figures/tables (figures: FigureWriter of out/experiments)."""
    df = load_builds(paths)
    s = ["## T1.5: Static measurements (memory, build time)", "",
         "From the build directories (build.json of build_benchmark.sh); no hardware runs. RAM and FLASH are the "
         "linker's numbers for the federate with the most RAM; overflowing configurations are built until the first "
         "federate that does not fit.", ""]
    if df.empty:
        return s + ["No builds found.", ""]
    df.drop(columns=["ram_groups"]).to_csv(out / "static.csv", index=False)
    fits = fits_per_series(df)
    with_mem = df[df["ram_max"].notna()] if "ram_max" in df else df.iloc[0:0]
    if len(with_mem):
        s += ["| build | peers | queue | stats | RAM [B] | RAM % | FLASH [B] | fits | build [s/federate] |",
              "|---|---|---|---|---|---|---|---|---|"]
        for r in with_mem.sort_values(SERIES_KEYS + ["max_peers"]).itertuples():
            pct = 100 * r.ram_max / r.ram_size if r.ram_size else math.nan
            s.append(f"| {r.build} | {r.max_peers} | {r.coap_send_queue} | {'yes' if r.coap_stats else 'no'} | "
                     f"{_fmt(r.ram_max)} | {_fmt(pct, 1)} | {_fmt(r.flash_max)} | "
                     f"{'yes' if r.fits else f'**no** (+{_fmt(r.ram_overflow)} B)'} | {_fmt(r.build_s_median, 1)} |")
        s.append("")
    if len(fits):
        s += ["### Findings", ""]
        for r in fits.itertuples():
            if not math.isnan(getattr(r, "ram_per_peer", math.nan)):
                line = (f"{r.series}: {r.ram_per_peer:.0f} B RAM per peer + {r.ram_fixed / 1024:.1f} KiB fixed "
                        f"(fit over {r.fitting} configurations, max. error {r.fit_max_abs_error:.0f} B) → at most "
                        f"{r.max_peers_fit} peers fit")
                if not math.isnan(getattr(r, "max_peers_from_overflow", math.nan)):
                    line += (f"; the smallest overflowing configuration ({r.smallest_overflowing_peers:.0f} peers) "
                             f"overflows by {r.overflow_bytes:,.0f} B → at most {r.max_peers_from_overflow} peers")
                s.append(f"- {line}.")
            else:
                s.append(f"- {r.series}: {r.fitting} fitting configuration(s), too few for a fit.")
        s.append("")
    links = []
    if plot_ram(df, fits, figures):
        links.append("T1.5_ram_vs_peers")
    if plot_breakdown(df, figures):
        links.append("T1.5_ram_breakdown")
    if plot_build_time(df, figures):
        links.append("T1.5_build_time")
    if len(fits):
        figures.table(fits, "T1.5_fits")
    if links:
        s += ["### Figures", "", *(f"![{n}](experiments/{n}.{figures.fmt})" for n in links), ""]
    return s
