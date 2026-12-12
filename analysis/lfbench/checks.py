"""Automatic checks of a run: can its results be trusted, and did it behave as planned?

Every check gives OK, WARN (look at the run's figures before using it) or FAIL (the run is incomplete or broken;
repeat it). Some deviations are the purpose of an experiment (e.g. tardy messages in T1.2, saturation in T2.2); the
experiment report (see experiments.py) marks them as expected instead of counting them.
"""

import math

import pandas as pd

from .benchmarks import is_per_round
from .metrics import has_fan_in
from .results import NS_PER_S
from .runtime import drop_details
from .shutdown import missing_shutdown, shutdown_table

OK, WARN, FAIL = "OK", "WARN", "FAIL"
ORDER = {OK: 0, WARN: 1, FAIL: 2}
CHECKS = ["federates", "measurements", "clock_sync", "saturation", "tardy", "shutdown", "runtime", "build"]

# A federate's steady measurements below this fraction of the median of the measuring federates -> WARN
MIN_MEASUREMENT_FRACTION = 0.9
# Lag growth over the steady part of the run above this -> WARN (saturated: the lag keeps growing)
MAX_LAG_GROWTH_US = 1000.0
# Discarded clock-sync rounds above this fraction -> WARN
MAX_DISCARDED_FRACTION = 0.1


def worst(statuses):
    return max(statuses, key=ORDER.get, default=OK)


def check_run(run, federates, summary):
    """[(check, status, detail)] of one run. federates: federate_table(run), summary: run_summary(run)."""
    f = federates.set_index("id")
    results = []

    def add(check, status, detail=""):
        results.append((check, status, detail))

    # all expected federates uploaded something
    if run.missing_ids:
        add("federates", FAIL, f"no results from ids {_ids(run.missing_ids)}")
    elif run.expected_ids is None:
        add("federates", WARN, "expected federates unknown (no build.json and no n)")
    else:
        add("federates", OK, f"{len(run.ids)} federates")

    # every federate that measures has (enough) measurements after the warm-up
    measuring = f[f["measurements"] > 0]
    if has_fan_in(run):  # the sender records only the complete aggregates (their number is a result, see fan_in)
        measuring = measuring.drop(run.special_id, errors="ignore")
    if measuring.empty:
        add("measurements", FAIL, "no measurements")
    elif is_per_round(run.bench, run.meta):  # only complete rounds are measured, the rest is a result (saturation)
        add("measurements", OK, f"{measuring['steady_measurements'].median():.0f} complete rounds per worker after "
                                "the warm-up (median)")
    else:
        median = measuring["steady_measurements"].median()
        few = measuring[measuring["steady_measurements"] < MIN_MEASUREMENT_FRACTION * median]
        none = few[few["steady_measurements"] == 0]
        if len(none):
            add("measurements", FAIL, f"ids {_ids(none.index)} have no measurements after the warm-up")
        elif len(few):
            add("measurements", WARN, f"ids {_ids(few.index)} have < {MIN_MEASUREMENT_FRACTION:.0%} of the median "
                                      f"({median:.0f}) measurements after the warm-up")
        else:
            add("measurements", OK, f"{median:.0f} per federate after the warm-up")

    # clock sync: every federate except the grandmaster synchronized and converged (|offset| within the noise floor
    # max(rtt/2, --threshold-us) from then on, see clocksync.convergence_time) before the warm-up ended
    if run.clock_rounds.empty:
        add("clock_sync", WARN, "no clock-sync records")
    else:
        synced = f[f["has_results"] & ~f["grandmaster"]]
        no_rounds = synced[synced["clock_rounds"].fillna(0) == 0]
        warmup_s = (run.warmup_end - run.start) / NS_PER_S
        late = synced[~(synced["convergence_s"] <= warmup_s)]  # NaN: never converged
        failed = int(summary["rounds_step_failed"])
        total = sum(int(summary[f"rounds_{r}"]) for r in ("adjusted", "stepped", "step_failed", "discarded"))
        discarded = summary["rounds_discarded"] / total if total else 0
        if len(no_rounds):
            add("clock_sync", FAIL, f"ids {_ids(no_rounds.index)} have no clock-sync rounds")
        elif len(late) or failed or discarded > MAX_DISCARDED_FRACTION:
            parts = []
            if len(late):
                parts.append(f"ids {_ids(late.index)} not converged by the end of the warm-up ({warmup_s:g} s): "
                             f"|offset| keeps exceeding max(rtt/2, threshold)")
            if failed:
                parts.append(f"{failed} failed steps")
            if discarded > MAX_DISCARDED_FRACTION:
                parts.append(f"{discarded:.0%} of the rounds discarded")
            add("clock_sync", WARN, "; ".join(parts))
        else:
            add("clock_sync", OK, f"converged after {summary['convergence_max_s']:.1f} s, "
                                  f"p99 error bound {summary['clock_error_p99_us']:.0f} µs")

    # saturation: the lag must not keep growing
    steady_s = (run.measurements["logical"].max() - run.warmup_end) / NS_PER_S if len(run.measurements) else 0
    growth = summary["lag_trend_us_per_s"] * steady_s
    incomplete = summary.get("incomplete_round_fraction")
    if incomplete is not None and incomplete > 0:  # FullyConnected with to_all: rounds that did not fit into P
        add("saturation", WARN, f"{incomplete:.1%} of the rounds incomplete ({summary['incomplete_rounds']} of "
                                f"{summary['incomplete_rounds'] + summary['complete_rounds']}): not all pongs back "
                                "within the period")
    elif isinstance(growth, float) and math.isnan(growth):
        add("saturation", OK, "too short to tell")
    elif growth > MAX_LAG_GROWTH_US:
        add("saturation", WARN, f"lag grows by {growth / 1e3:.1f} ms over the run "
                                f"({summary['lag_trend_us_per_s']:.0f} µs/s)")
    else:
        add("saturation", OK, f"lag trend {summary['lag_trend_us_per_s']:.1f} µs/s")

    # tardy inputs of the non-special federates (late replies of a fan-in are part of its result)
    tardy = run.tardy[run.tardy.index != run.special_id]
    if run.has_tardy_flags:  # counted in the steady window, like the latencies
        steady = run.steady_tardy()
        steady = steady[steady.index != run.special_id]
        outside = f"; {int(tardy.sum())} over the whole run" if tardy.sum() != steady.sum() else ""
        if steady.sum():
            add("tardy", WARN, f"{int(steady.sum())} tardy measurements at {int((steady > 0).sum())} federates "
                               f"({summary['tardy_fraction']:.2%} per measurement) after the warm-up{outside}")
        else:
            add("tardy", OK, f"none after the warm-up{outside}")
    elif tardy.sum():
        add("tardy", WARN, f"{int(tardy.sum())} tardy inputs at {int((tardy > 0).sum())} federates "
                           f"({summary['tardy_fraction']:.2%} per measurement, whole run)")
    else:
        add("tardy", OK, "none")

    # coordinated shutdown at one tag
    if run.shutdown.empty:
        add("shutdown", WARN, "no shutdown records")
    else:
        s = shutdown_table(run)
        missing, inconsistent = missing_shutdown(run), list(s.index[~s["consistent"].astype(bool)])
        if missing or inconsistent:
            # A missing record means a federate did not shut down (FAIL). Another shutdown tag is a known limitation
            # of the shutdown coordination (the stop tag is flooded without lead time, see experiments.py) and does
            # not invalidate the measurements: WARN, so the run stays in the findings.
            add("shutdown", FAIL if missing else WARN, "; ".join(
                ([f"no shutdown record from ids {_ids(missing)}"] if missing else [])
                + ([f"ids {_ids(inconsistent)} shut down at another tag (known limitation)"] if inconsistent else [])))
        elif not s["requested"].any():
            add("shutdown", WARN, "no federate requested the shutdown (timeout?)")
        else:
            add("shutdown", OK, f"all at one tag, max {summary['shutdown_propagation_max_us'] / 1e3:.1f} ms "
                                "after the request")

    # runtime record: nothing dropped by the runtime, no message lost by a CoAP channel (older firmware sends no record)
    if "drops" not in f:
        add("runtime", OK, "no runtime records (older firmware)")
    else:
        with_record = f[f["has_results"] & f["drops"].notna()]
        without = f[f["has_results"] & f["drops"].isna()]
        drops = drop_details(with_record)
        lost = {c: int(with_record[f"coap_{c}"].sum()) for c in ("failed", "dropped")}
        lost = {c: n for c, n in lost.items() if n}
        if drops or lost or len(without):
            parts = [f"{n} {e}" for e, n in drops.items()]
            if drops:
                parts[0] = f"ids {_ids(with_record.index[with_record['drops'] > 0])} dropped: " + parts[0]
            parts += [f"{n} CoAP messages {c}" for c, n in lost.items()]
            if len(without):
                parts.append(f"no runtime record from ids {_ids(without.index)}")
            add("runtime", WARN, "; ".join(parts))
        else:
            add("runtime", OK, f"no drops, max CPU main {with_record['cpu_main_pct'].max():.0f} %")

    # provenance: firmware from build_benchmark.sh (build id checked by the collector)
    if run.expected_ids is not None and run.positions is not None:
        add("build", OK, str(run.meta.get("experiment", "no experiment")))
    else:
        add("build", WARN, "no build.json: parameters from the name or the command line")
    return results


def _ids(ids):
    ids = list(ids)
    return ", ".join(map(str, ids)) if len(ids) <= 10 else f"{', '.join(map(str, ids[:10]))}, ... ({len(ids)})"


def checks_table(rows):
    """Long table (run, check, status, detail) from {run name: check_run(...)}."""
    return pd.DataFrame([(name, *r) for name, results in rows.items() for r in results],
                        columns=["run", "check", "status", "detail"])


def checks_markdown(table):
    """Overview (one row per run, one column per check) and the details of every WARN and FAIL."""
    if table.empty:
        return "# Run checks\n\nNo runs.\n"
    wide = table.pivot(index="run", columns="check", values="status").reindex(columns=CHECKS)
    lines = ["# Run checks", "",
             "OK: usable. WARN: look at the run's figures before using it. FAIL: incomplete or broken, repeat it.",
             "Expected deviations (e.g. tardy inputs in T1.2) are marked in report.md.", "",
             "| run | " + " | ".join(CHECKS) + " |", "|---|" + "---|" * len(CHECKS)]
    for run, row in wide.iterrows():
        lines.append(f"| {run} | " + " | ".join("" if pd.isna(v) else v for v in row) + " |")
    issues = table[table["status"] != OK]
    if len(issues):
        lines += ["", "## Details", ""]
        for run, g in issues.groupby("run", sort=False):
            lines.append(f"- **{run}**")
            lines += [f"  - {r.check}: {r.status}, {r.detail}" for r in g.itertuples()]
    return "\n".join(lines) + "\n"
