#!/usr/bin/env python3
"""
Analyzes the benchmark results collected by the metrics-collector and writes plots for the thesis.

Every directory below the given paths that contains collector files (<id>.csv, <id>-tardy.csv, <id>-clocksync.csv,
<id>-startup.csv, <id>-shutdown.csv) is one run. Its benchmark, parameters and federates are read from run.json.
Runs recorded with `metrics-collector -build builds/<name>` (firmware from build_benchmark.sh) have the complete build.json in it: the
program, every parameter and configured literal, and every federate with its id, instance and bank index, so the
special federate (LatencyChain/RunningLight: srcdst, Star/Lighthouse: sender, Metronome: conductor) and the order of
a chain are known. For older runs, the benchmark and parameters come from `metrics-collector -name ... -param
key=value`, the directory name (e.g. "LatencyChain-30fwd-tcp") or --set key=value, and the special federate is
assumed to have the lowest id.

Output (default: analysis/figures; for the thesis use -o ../thesis/figures/results):
    report.md            start here: per experiment of the run plan (T1.1 ...) the runs, their key numbers and
                         checks, findings, figures (experiments/) and the parameters of the dependent experiments
    checks.md, .csv      per run: are the results complete and usable (federates, measurements, clock sync,
                         saturation, tardy inputs, shutdown, runtime drops, build)? OK / WARN / FAIL with details
    <run>/*.svg          figures of one run
    <run>/*.csv          the data derived for them, same name (box statistics per federate, median and maximum per
                         tag, spread per tag, error bound per hop count), and clock_rounds.csv (every valid
                         clock-sync round with its error bound and drift)
    <run>/federates.csv  statistics per federate (including startup, clock drift, shutdown)
    summary.csv          statistics per run
    sweeps/*.svg         figures across runs: vs. n, CAL grid (after x maxwait), vs. period, fan-in vs. the
                         sender's maxwait (Star with replies)
    sweeps/*.csv         their points: one row per line and x value (mean over repeated runs, number of runs)
    static.csv           with --builds: memory and build time per build directory (T1.5, section in report.md;
                         figures and fits in experiments/T1.5_*)
Times in the CSV files are in the unit of the column suffix (_us, _ms; t: s since the federation start, logical: ns).

Setup (once, in lf-zephyr-uc-template):
    python3 -m venv analysis/.venv && analysis/.venv/bin/pip install -r analysis/requirements.txt
Usage:
    analysis/.venv/bin/python analysis/analyze.py results [-o OUT] [--warmup 10]
    analysis/.venv/bin/python analysis/analyze.py --builds builds/T1.5 [-o OUT]   (static measurements only)
"""

import argparse
from pathlib import Path

import pandas as pd

from lfbench.benchmarks import parse_value
from lfbench.checks import WARN, check_run, checks_markdown, checks_table, worst
from lfbench.experiments import assign, write_report
from lfbench.metrics import federate_table, run_summary
from lfbench.plots.run import plot_run
from lfbench.plots.style import FigureWriter
from lfbench.plots.sweeps import plot_sweeps
from lfbench.results import find_runs, load_run
from lfbench.shutdown import missing_shutdown, shutdown_table
from lfbench.static import write_static


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="result directories (searched recursively for runs)")
    ap.add_argument("--builds", nargs="+", default=[], metavar="DIR",
                    help="build directories of build_benchmark.sh (searched recursively for build.json): static "
                         "memory and build time (T1.5), appended to report.md")
    ap.add_argument("-o", "--out", type=Path, default=Path(__file__).resolve().parent / "figures",
                    help="output directory (default: analysis/figures)")
    ap.add_argument("--warmup", type=float, default=10.0,
                    help="seconds after the federation start that the statistics exclude (default 10)")
    ap.add_argument("--threshold-us", type=float, default=100.0,
                    help="clock-sync convergence: minimum noise floor for |offset| in µs; a round counts as converged if "
                         "|offset| <= max(rtt/2, threshold) (see clocksync.convergence_time; default 100)")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                    help="override run metadata for all runs, e.g. --set benchmark=Star --set after_ms=10")
    ap.add_argument("--format", default="svg", help="figure format (default svg)")
    args = ap.parse_args()
    if not args.paths and not args.builds:
        ap.error("give result directories, --builds, or both")
    return args


def append_static(args):
    """T1.5 section of report.md (a report of its own if there are no runs)."""
    if not args.builds:
        return
    args.out.mkdir(parents=True, exist_ok=True)
    section = write_static(args.builds, args.out, FigureWriter(args.out / "experiments", args.format))
    path = args.out / "report.md"
    text = path.read_text() if args.paths and path.exists() else "# Experiment report\n\n"
    path.write_text(text.rstrip("\n") + "\n\n" + "\n".join(section) + "\n")
    print(f"  {path} (T1.5)")


def main():
    args = parse_args()
    overrides = {k.strip(): parse_value(v.strip()) for k, _, v in (kv.partition("=") for kv in args.set)}
    threshold_ns = args.threshold_us * 1e3

    if not args.paths:
        append_static(args)
        return
    paths = find_runs(args.paths)
    if not paths:
        raise SystemExit("no result files found")
    summaries, checks = [], {}
    for path in paths:
        run = load_run(path, overrides, args.warmup)
        print(f"{run.name}: {run.meta['benchmark']}, {len(run.ids)} federates"
              + (f", special federate id {run.special_id}" if run.special_id is not None else ""))
        in_warmup = run.measurements.groupby("id")["steady"].any().loc[lambda s: ~s].index
        for fid in in_warmup:
            print(f"  warning: all measurements of id {fid} are in the warm-up (--warmup {args.warmup:g})")
        if run.missing_ids:
            print(f"  warning: no results from ids {run.missing_ids} (expected {len(run.expected_ids)} federates)")
        if missing := missing_shutdown(run):
            print(f"  warning: no shutdown record from ids {missing}")
        if not (s := shutdown_table(run))["consistent"].all():
            print(f"  warning: ids {list(s.index[~s['consistent']])} shut down at another tag than the majority")
        out = FigureWriter(args.out / run.name, args.format)
        plot_run(run, out, threshold_ns)
        federates = federate_table(run, threshold_ns)
        out.table(federates, "federates")
        summary = run_summary(run, threshold_ns)
        checks[run.name] = check_run(run, federates, summary)
        summary["checks"] = worst(status for _, status, _ in checks[run.name])
        summary["saturated"] = dict((c, s) for c, s, _ in checks[run.name])["saturation"] == WARN
        summaries.append(summary)

    summary = pd.DataFrame(summaries)
    summary["experiment"] = assign(summary)
    checks = checks_table(checks)
    root = FigureWriter(args.out, args.format)
    root.table(summary, "summary")
    root.table(checks, "checks")
    (args.out / "checks.md").write_text(checks_markdown(checks))
    print(f"  {args.out / 'checks.md'}")
    plot_sweeps(summary, FigureWriter(args.out / "sweeps", args.format))
    write_report(summary, checks, args.out, FigureWriter(args.out / "experiments", args.format))
    append_static(args)


if __name__ == "__main__":
    main()
