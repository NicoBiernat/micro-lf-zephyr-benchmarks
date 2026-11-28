"""The benchmarks and the run metadata (benchmark, n, channel, after, maxwait, period, ...)."""

import dataclasses
import math
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Benchmark:
    name: str
    special: str | None  # instance name of the special federate (source, sender, conductor), if any
    chain: tuple  # instance names along a chain (banks in bank order); empty if the federates do not form a chain
    metric: str  # column of the main metric: "latency" or "lag"
    metric_label: str
    has_spread: bool  # the federates react at the same logical times, so their spread is meaningful

    @property
    def has_special(self):
        return self.special is not None

    @property
    def is_chain(self):
        """Forwarder at position i (0-based, see Run.bank_index) is i + 1 hops from the source."""
        return bool(self.chain)


BENCHMARKS = [
    # srcdst -> fwds[0] -> ... -> fwds[n_fwds - 1] -> last -> srcdst
    Benchmark("LatencyChain", "srcdst", ("fwds", "last"), "latency", "end-to-end latency", False),
    Benchmark("RunningLight", "srcdst", ("fwds",), "latency", "end-to-end latency", False),
    Benchmark("FullyConnected", None, (), "latency", "round-trip time", True),
    Benchmark("Star", "sender", (), "latency", "one-way latency", True),
    Benchmark("Lighthouse", "sender", (), "latency", "one-way latency", True),
    Benchmark("Metronome", "conductor", (), "lag", "lag", True),
]
GENERIC = Benchmark("generic", None, (), "latency", "latency", True)

TIME = re.compile(r"^(\d+(?:\.\d+)?)\s*(nsecs?|ns|usecs?|us|msecs?|ms|secs?|seconds?|s|mins?|minutes?|hours?|h|days?|d|"
                  r"weeks?)$")
UNIT_MS = {"ns": 1e-6, "us": 1e-3, "ms": 1, "s": 1e3, "min": 6e4, "h": 3.6e6, "d": 8.64e7, "week": 6.048e8}


def time_ms(v):
    """An LF time value ("10ms", "1 s", 0, "forever") in ms, None if v is no time."""
    if v == 0 or v == "0":
        return 0
    if isinstance(v, str) and v.lower() in ("forever", "never"):
        return math.inf
    m = TIME.match(v.strip()) if isinstance(v, str) else None
    if not m:
        return None
    unit = m.group(2).lower()
    unit = next(u for u in ("nsec", "ns", "usec", "us", "msec", "ms", "min", "week", "s", "h", "d")
                if unit.startswith(u))
    factor = UNIT_MS[{"nsec": "ns", "usec": "us", "msec": "ms"}.get(unit, unit)]
    ms = float(m.group(1)) * factor
    return int(ms) if ms == int(ms) else ms


def build_meta(info):
    """Metadata of a run from build.json (copied into run.json by `metrics-collector -build`): every parameter and
    configured literal, times as <key>_ms in ms (e.g. after=10ms -> after_ms=10)."""
    meta = {}
    for key, v in {**info.get("params", {}), **info.get("config", {})}.items():
        ms = time_ms(v)
        if ms is not None and not isinstance(v, bool):
            meta[f"{key}_ms"] = ms
        else:
            meta[key] = v
    if info.get("channel"):
        meta["channel"] = info["channel"]
    return meta


def _letters(s):
    return re.sub(r"[^a-z]", "", s.lower())


def find_benchmark(name):
    """The benchmark whose name is a prefix of name (ignoring case and separators), e.g. "latency_chain_8nodes"."""
    key = _letters(name or "")
    return next((b for b in BENCHMARKS if key.startswith(_letters(b.name))), GENERIC)


def is_true(v):
    """A boolean parameter from build.json (bool) or run.json / the command line (string or number)."""
    return v is True or (isinstance(v, str) and v.lower() in ("true", "1", "yes")) or (
        isinstance(v, (int, float)) and not isinstance(v, bool) and v == 1)


def is_per_round(bench, meta):
    """FullyConnected with to_all: one measurement per round = time from the start of the round until its last pong
    (round completion time); rounds that do not complete within the period are incomplete (see incomplete_rounds)."""
    return bench.name == "FullyConnected" and is_true(meta.get("to_all"))


def configured(bench, meta):
    """The benchmark as configured by the run's parameters (to_all changes the main metric of FullyConnected)."""
    if is_per_round(bench, meta):
        return dataclasses.replace(bench, metric_label="round completion time")
    return bench


def parse_value(v):
    """A metadata value from run.json or the command line: numbers as numbers, "forever" as infinity."""
    if not isinstance(v, str):
        return v
    if v.lower() in ("forever", "inf", "infinity", "never"):
        return math.inf
    try:
        return float(v) if "." in v else int(v)
    except ValueError:
        return v


def guess_meta(dirname, bench):
    """Metadata guessed from the name of the run directory, e.g. "LatencyChain-30fwd-tcp" or "Star-after10ms"."""
    low = dirname.lower()
    meta = {"benchmark": bench.name, "channel": "tcp" if "tcp" in low else "coap"}
    m = re.search(r"(\d+)[-_]?(fwds?|workers?|receivers?|nodes?|feds?|federates?|n)(?![a-z])", low)
    if m:
        # "nodes"/"federates" count all federates, n does not include the special federate
        counts_all = m.group(2).startswith(("node", "fed"))
        meta["n"] = int(m.group(1)) - (1 if counts_all and bench.has_special else 0)
    for key in ("after", "maxwait", "period"):
        m = re.search(key + r"[-_]?(\d+)ms", low)
        if m:
            meta[key + "_ms"] = int(m.group(1))
    return meta
