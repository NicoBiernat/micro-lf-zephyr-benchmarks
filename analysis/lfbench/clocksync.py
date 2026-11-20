"""Quantities derived from the clock-sync records (see "Clock-sync data collection" in thesis/notes/benchmark-plan.md).

The error bound of a round, |offset| + rtt/2, bounds the clock error of a federate relative to its master: the
measured offset plus the worst-case path asymmetry, which a two-way exchange cannot observe.

Between two rounds, the clock drifts. The next round measures the error that accumulated, so between rounds k and
k + 1 the bound grows linearly from e_k to e_{k+1} (if e_{k+1} > e_k): if the error grows linearly (constant drift),
its absolute value is convex and stays below this interpolation. After the last round, the growth rate of the last
interval is extrapolated.
"""

from functools import cache

import numpy as np
import pandas as pd

from .results import NS_PER_S

RESULTS = ["adjusted", "stepped", "step_failed", "discarded"]


@cache
def valid_rounds(run):
    """Rounds that measured an offset (not discarded), in chronological order."""
    c = run.clock
    return c[(c["result"] != "discarded") & (c["error_bound"] >= 0)].sort_values("synced_time")


def steady_rounds(run):
    """Valid rounds after the warm-up."""
    r = valid_rounds(run)
    return r[r["synced_time"] >= run.warmup_end]


@cache
def bound_growth(run):
    """Valid rounds with the growth rate of the error bound until the next round (ns/ns, >= 0; see above)."""
    r = valid_rounds(run)
    g = r.groupby("id")
    growth = ((g["error_bound"].shift(-1) - r["error_bound"]).clip(lower=0)
              / (g["synced_time"].shift(-1) - r["synced_time"])).astype(float)
    return r.assign(growth=growth.groupby(r["id"]).ffill())


def error_bound_at(run, df, time_column="physical"):
    """Error bound of each row of df (columns id and time_column, synchronized time): the bound of the last round of
    that federate before the time plus the drift since then. 0 on the grandmaster, NaN if unknown (no record or before
    the first round)."""
    rounds = bound_growth(run)[["id", "synced_time", "error_bound", "growth"]]
    left = df[["id", time_column]].reset_index().sort_values(time_column)
    merged = pd.merge_asof(left, rounds, left_on=time_column, right_on="synced_time", by="id", direction="backward")
    drift = (merged["growth"].fillna(0) * (merged[time_column] - merged["synced_time"])).astype(float)
    bound = (merged["error_bound"].astype(float) + drift).set_axis(merged["index"]).reindex(df.index)
    bound[df["id"].isin(run.grandmasters)] = 0.0
    return bound


CONVERGENCE_WINDOW = 5  # rounds per median window in convergence_time


def noise_floor(rounds, threshold_ns):
    """Per round: the |offset| that cannot be told apart from measurement noise, max(rtt/2, threshold)."""
    return np.maximum(rounds["rtt"].astype(float) / 2, threshold_ns)


def convergence_time(run, threshold_ns, window=CONVERGENCE_WINDOW):
    """Per federate: time (s since the start) at which its clock sync converged, NaN if never.

    A two-way exchange cannot tell a clock offset of up to rtt/2 from an asymmetric path (the same argument as the
    error bound above), so a measured |offset| <= rtt/2 is consistent with a correct clock. On the RP2040/W5500 boards
    this noise floor (rtt 7-15 ms) is far above the actual clock error after the first step: the board clocks drift by
    ~40 ppm, i.e. 40 µs per 1 s round, but the measured |offset| scatters by 0.3-4 ms in every round. A fixed absolute
    threshold (e.g. 100 µs) therefore measures the noise, not the convergence, and dates it to the last noisy round.

    Instead, each round's |offset| is normalized by its own noise floor, max(rtt/2, threshold): x = |offset| / floor.
    The threshold only matters where rtt/2 is smaller, e.g. on a fast LAN. A federate counts as converged from the
    first round i with
      - x_i <= 1 and no step (stepped or step_failed) in round i or later: a step means that the controller found the
        clock off by more than its step threshold, i.e. not converged; and
      - the median of x over every window of `window` consecutive rounds from i on is <= 1: single rounds above the
        noise floor (a delayed timestamp, an asymmetric retransmission) are outliers, not a lost synchronization,
        whereas a clock that keeps drifting away or oscillating beyond rtt/2 exceeds the floor in most rounds of a
        window and is never converged.
    The median is robust to fewer than window/2 outliers per window. An absolute threshold on a rolling median
    (without rtt/2) would still measure the noise; a threshold relative to the run's own steady-state |offset| would
    adapt to a clock that never settles and declare it converged.
    """

    def converged(g):
        x = (g["offset"].abs().astype(float) / noise_floor(g, threshold_ns)).to_numpy()
        n = len(g)
        w = min(window, n)
        ok = x <= 1
        # median over the windows [j, j + w) for j = 0 .. n - w; windows that start later are not full
        medians = pd.Series(x).rolling(w).median().to_numpy()[w - 1:]
        ok_window = np.ones(n, dtype=bool)
        ok_window[:len(medians)] = medians <= 1
        stepped = np.flatnonzero(g["result"].isin(["stepped", "step_failed"]).to_numpy())
        bad = np.flatnonzero(~ok_window)
        # i must be past every bad window start, every step and be a good round itself
        start = max(bad[-1] + 1 if len(bad) else 0, stepped[-1] + 1 if len(stepped) else 0)
        good = np.flatnonzero(ok[start:])
        if not len(good):
            return np.nan
        return (g["synced_time"].iloc[start + good[0]] - run.start) / NS_PER_S

    return _per_federate(valid_rounds(run), ["offset", "rtt", "result", "synced_time"], converged)


def drift_ppm(run):
    """Per federate: frequency correction of the board clock in ppm, the slope of (synced - hw) over hw in the steady
    state (only adjusted rounds; a step would distort the slope)."""

    def slope(g):
        if len(g) < 3:
            return np.nan
        hw = (g["hw_time"] - g["hw_time"].iloc[0]).astype(float)
        return np.polyfit(hw, (g["synced_time"] - g["hw_time"]).astype(float), 1)[0] * 1e6

    r = steady_rounds(run)
    return _per_federate(r[r["result"] == "adjusted"], ["hw_time", "synced_time"], slope)


def _per_federate(rounds, columns, f):
    """f applied to the rounds of each federate, as a Series id -> value (also if there are no rounds)."""
    if rounds.empty:
        return pd.Series(dtype=float)
    return rounds.groupby("id")[columns].apply(f)


def round_results(run):
    """Per federate: number of recorded rounds per result (adjusted, stepped, step_failed, discarded)."""
    counts = run.clock.groupby(["id", "result"]).size().unstack(fill_value=0)
    return counts.reindex(columns=RESULTS, fill_value=0)


def hops(run):
    """Per federate: hops to the grandmaster (priority of its rounds)."""
    return steady_rounds(run).groupby("id")["priority"].median().astype(int)
