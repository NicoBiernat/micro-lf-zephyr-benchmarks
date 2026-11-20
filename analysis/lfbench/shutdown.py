"""The coordinated shutdown: a federate requests it (env->request_shutdown) when its benchmark is done, and all
federates should shut down at the same tag.

Two properties are checked:
- consistency: every federate executes its shutdown reaction at the same tag (time and microstep). A federate with a
  different tag, or without a shutdown record although others have one, did not shut down with the federation.
- propagation: how long after the first request (physical time of the requester) each federate executes its shutdown
  reaction. Both times are synchronized clocks, so the value includes the clock-sync error.
"""

import pandas as pd


def shutdown_table(run):
    """Per federate with a shutdown record: tag, whether it is the tag of the majority, whether the federate requested
    the shutdown, the propagation delay (ns since the first request) and the lag of the shutdown reaction (ns).
    Empty if the run has no shutdown records."""
    s = run.shutdown
    if s.empty:
        return pd.DataFrame(columns=["shutdown_time", "shutdown_microstep", "consistent", "requested",
                                     "propagation", "shutdown_lag"])
    tags = list(zip(s["shutdown_time"], s["shutdown_microstep"]))
    majority = max(set(tags), key=tags.count)
    requested = s["request_physical"].notna()
    first_request = s.loc[requested, "request_physical"].min() if requested.any() else pd.NA
    return pd.DataFrame({
        "shutdown_time": s["shutdown_time"],
        "shutdown_microstep": s["shutdown_microstep"],
        "consistent": [t == majority for t in tags],
        "requested": requested,
        "propagation": (s["shutdown_physical"] - first_request).astype("Float64"),
        "shutdown_lag": s["shutdown_lag"],
    })


def missing_shutdown(run):
    """Federates of the run without a shutdown record, if the run has shutdown records at all (older runs do not)."""
    if run.shutdown.empty:
        return []
    return sorted(set(run.expected_ids or run.ids) - set(run.shutdown.index))


def shutdown_delay(run):
    """Logical time (ns) from the first requested tag to the shutdown tag of the majority, NaN without a request."""
    t = shutdown_table(run)
    s = run.shutdown
    if t.empty or not t["requested"].any():
        return float("nan")
    majority = t.loc[t["consistent"], "shutdown_time"].iloc[0]
    return float(majority - s.loc[t["requested"], "request_time"].min())
