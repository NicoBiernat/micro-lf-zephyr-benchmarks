"""Loading the results of one run, as written by the metrics-collector (see metrics-collector/main.go):

    <id>.csv            logical, physical, latency, lag (ns), one row per measurement
    <id>-tardy.csv      tardy_count, tardiness (ns)
    <id>-clocksync.csv  rounds_total, seq, result, priority, master_index, hw_time, synced_time, offset, rtt,
                        correction_ppb, error_bound (the grandmaster writes one row without a round)
    <id>-startup.csv    boot_hw, startup_hw, startup_physical, start_time, boot_synced, boot_to_start, startup_lag
    <id>-shutdown.csv   shutdown_hw, shutdown_physical, shutdown_time, shutdown_microstep, request_physical,
                        request_time, request_microstep (empty if the federate did not request the shutdown),
                        shutdown_lag, request_to_shutdown
    <id>-runtime.csv    version, ev_<event>, connected_hw, handshake_hw, negotiated_hw (empty if not reached),
                        cycles_all, cycles_<thread group>, stack_<thread group>, coap_<counter>, net_<counter>
                        (see runtime.py)
    run.json            optional: build.json of the build (metrics-collector -build; program, parameters, configured
                        literals and the federates with id, instance and bank index) or the benchmark and parameters
                        given by hand (metrics-collector -name ... -param key=value)
    placement.json      optional (run_benchmarks.py): the controller (board) each federate ran on; without it the
                        id is the board

<id> is the last byte of the IP address of the federate. With build.json, the role (special federate, position in
the bank or chain) of every id is known. Without, the federates are assumed to have consecutive ids, starting at
the lowest id (or at the first_id parameter, if given), and the special federate has the lowest id.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from .benchmarks import GENERIC, Benchmark, build_meta, configured, find_benchmark, guess_meta, is_true, parse_value

NS_PER_S = 1e9
ID_FILE = re.compile(r"^(\d+)(?:-(tardy|clocksync|startup|shutdown|runtime))?\.csv$")
MEASUREMENT_COLUMNS = ["logical", "physical", "latency", "lag"]
CLOCK_COLUMNS = ["seq", "priority", "master_index", "hw_time", "synced_time", "offset", "rtt", "correction_ppb",
                 "error_bound"]
STARTUP_COLUMNS = ["start_time", "boot_to_start", "startup_lag"]
SHUTDOWN_COLUMNS = ["shutdown_physical", "shutdown_time", "shutdown_microstep", "request_physical", "request_time",
                    "request_microstep", "shutdown_lag"]


@dataclass(eq=False)  # compared (and cached) by identity
class Run:
    path: Path
    meta: dict
    bench: Benchmark
    ids: list
    special_id: int | None  # the lowest id, if the benchmark has a special federate
    start: int  # start of the federation (ns, synchronized time)
    warmup_end: int  # measurements before this logical time are excluded from the statistics
    # id, logical, physical, latency, lag (ns), plus t (s since start), steady (after the warm-up), x (plot position)
    measurements: pd.DataFrame
    clock: pd.DataFrame  # id + CLOCK_COLUMNS + result, one row per recorded round
    clock_rounds: pd.Series  # id -> total number of rounds
    grandmasters: set
    startup: pd.DataFrame  # index id: STARTUP_COLUMNS (ns)
    tardy: pd.Series  # id -> number of tardy inputs
    shutdown: pd.DataFrame  # index id: SHUTDOWN_COLUMNS (ns; request columns <NA> if not requested)
    runtime: pd.DataFrame  # index id: all columns of <id>-runtime.csv (milestones <NA> if not reached)
    expected_ids: list | None  # ids of all federates of the run, None if n is unknown
    positions: pd.Series | None  # id -> position (see bank_index) from build.json, None without
    # id -> "zephyr" or "native" (federate on a Linux host, native_federates) from build.json; empty without
    platforms: dict = field(default_factory=dict)
    # id -> controller id (board) from placement.json (run_benchmarks.py); runs without it: the board is the id
    controllers: dict = field(default_factory=dict)
    # measurements from this logical time on are excluded from the statistics (cool-down): one period before the first
    # shutdown request. The stop is flooded without lead time, so the last frame/round is handled while the federates
    # stop (Star: latencies up to one period, tardy chunks). None without a request.
    cooldown_start: int | None = None

    @property
    def name(self):
        return self.path.name

    @property
    def workers(self):
        """Measurements of all federates except the special one."""
        return self.measurements[self.measurements["id"] != self.special_id]

    @property
    def steady(self):
        """Measurements after the warm-up and before the cool-down."""
        return self.measurements[self.measurements["steady"]]

    @property
    def has_tardy_flags(self):
        """Every measurement says whether its input was tardy (firmware since 2026-12-10). Then the tardy inputs are
        counted over the same window as the latencies (steady) instead of the whole run (tardy)."""
        return len(self.measurements) > 0 and bool(self.measurements["tardy"].notna().all())

    def steady_tardy(self):
        """id -> tardy measurements after the warm-up and before the cool-down (only with has_tardy_flags)."""
        return self.steady.groupby("id")["tardy"].sum().astype("int64")

    @property
    def missing_ids(self):
        """Expected federates without any result file (they did not upload, e.g. because they crashed)."""
        return sorted(set(self.expected_ids or []) - set(self.ids))

    def bank_index(self, ids):
        """Position of federates (ids: scalar, Series or Index): the special federate is -1, the others are numbered
        from 0 in bank order, along the chain for a chain benchmark. Without build.json: the id relative to the
        first non-special id (missing federates leave gaps)."""
        if self.positions is not None:
            return self.positions[ids] if pd.api.types.is_scalar(ids) else ids.map(self.positions)
        first = self.special_id + 1 if self.special_id is not None else min(self.ids)
        return ids - first

    def x(self, ids):
        """Plot position of federates: the bank index, + 1 for a chain, where it is the hop count."""
        return self.bank_index(ids) + (1 if self.bench.is_chain else 0)


def find_runs(paths):
    """All directories below the given paths that contain collector files."""
    runs = []
    for p in map(Path, paths):
        if not p.is_dir():
            raise SystemExit(f"not a directory: {p}")
        for d in [p, *sorted(d for d in p.rglob("*") if d.is_dir())]:
            if any(ID_FILE.match(f.name) for f in d.iterdir() if f.is_file()):
                runs.append(d)
    return list(dict.fromkeys(runs))


def load_run(path, overrides, warmup_s):
    files = {}  # kind ("" for the measurements) -> {id: path}
    for f in path.iterdir():
        if m := ID_FILE.match(f.name):
            files.setdefault(m.group(2) or "", {})[int(m.group(1))] = f
    ids = sorted({i for per_kind in files.values() for i in per_kind})

    info = json.loads((path / "run.json").read_text()) if (path / "run.json").exists() else {}
    federates = info.pop("federates", None)  # from build.json
    meta = {k: parse_value(v) for k, v in info.items() if not isinstance(v, (dict, list))}
    meta.update(build_meta(info))
    meta.update(overrides)
    bench = find_benchmark(meta.get("benchmark") or meta.get("program") or path.name)
    if federates is None:
        meta = {**guess_meta(path.name, bench), **meta}
    if bench is not GENERIC:
        meta["benchmark"] = bench.name
    if "to_all" in meta:
        meta["to_all"] = is_true(meta["to_all"])
    bench = configured(bench, meta)

    measurements = _concat({i: _read_measurements(f) for i, f in files.get("", {}).items()},
                           ["id", *MEASUREMENT_COLUMNS, "tardy"])
    clock_files = {i: _read_csv(f) for i, f in files.get("clocksync", {}).items()}
    clock_rounds = pd.Series({i: int(df["rounds_total"].iloc[0]) for i, df in clock_files.items() if len(df)},
                             dtype="int64")
    clock = _concat({i: _clock_rounds(df) for i, df in clock_files.items()}, ["id", *CLOCK_COLUMNS, "result"])
    grandmasters = {i for i, n in clock_rounds.items() if n == 0 and not (clock["id"] == i).any()}
    startup = pd.DataFrame({i: _read_csv(f)[STARTUP_COLUMNS + ["boot_hw"]].iloc[0]
                            for i, f in files.get("startup", {}).items()},
                           index=STARTUP_COLUMNS + ["boot_hw"]).T.apply(_int64)
    tardy = pd.Series({i: int(_read_csv(f)["tardy_count"].iloc[0]) for i, f in files.get("tardy", {}).items()},
                      dtype="int64")
    shutdown = pd.DataFrame({i: _read_csv(f)[SHUTDOWN_COLUMNS].iloc[0] for i, f in files.get("shutdown", {}).items()},
                            index=SHUTDOWN_COLUMNS).T.apply(_int64)
    runtime_rows = {i: _read_csv(f).iloc[0] for i, f in files.get("runtime", {}).items()}
    runtime = pd.DataFrame(runtime_rows).T.apply(_int64) if runtime_rows else pd.DataFrame()

    positions = None
    if federates is not None:
        special_id, positions = _roles(federates, bench)
        expected_ids = sorted(positions.index)
        meta["n"] = len(expected_ids) - (1 if special_id is not None else 0)  # without the special federate
    elif "n" in meta and ids:  # given in run.json, on the command line or in the directory name
        special_id = ids[0] if bench.has_special else None
        first = meta.get("first_id", ids[0])
        expected_ids = list(range(first, first + int(meta["n"]) + (1 if bench.has_special else 0)))
    else:
        special_id = ids[0] if bench.has_special and ids else None
        expected_ids = None
        meta["n"] = len(ids) - (1 if bench.has_special else 0)
    if len(startup):
        start = int(startup["start_time"].min())
    elif len(measurements):
        start = int(measurements["logical"].min())
    else:
        start = 0
    run = Run(path, meta, bench, ids, special_id, start, start + int(warmup_s * NS_PER_S), measurements, clock,
              clock_rounds, grandmasters, startup, tardy, shutdown, runtime, expected_ids, positions)
    if federates is not None:
        run.platforms = {int(f["id"]): f.get("platform", "zephyr") for f in federates}
    if (path / "placement.json").exists():
        placed = json.loads((path / "placement.json").read_text())["federates"]
        run.controllers = {int(f["id"]): int(f["controller"]) for f in placed}
    m = run.measurements
    m["t"] = (m["logical"] - start) / NS_PER_S
    run.cooldown_start = _cooldown_start(run)
    m["steady"] = m["logical"] >= run.warmup_end
    if run.cooldown_start is not None:
        m["steady"] &= m["logical"] < run.cooldown_start
    m["x"] = run.x(m["id"])
    return run


def _cooldown_start(run):
    """One period (from the parameters, else the median spacing of the measured tags) before the first requested
    shutdown tag; None without a request."""
    requested = run.shutdown["request_time"].dropna() if "request_time" in run.shutdown else pd.Series(dtype=float)
    if requested.empty:
        return None
    period_ms = run.meta.get("period_ms")
    if isinstance(period_ms, (int, float)) and period_ms > 0 and period_ms != float("inf"):
        period = int(period_ms * 1e6)
    else:
        tags = pd.Series(run.measurements["logical"].unique()).sort_values()
        period = int(tags.diff().median()) if len(tags) > 1 else 0
    return int(requested.astype("int64").min()) - period


def _roles(federates, bench):
    """Special federate id and positions (id -> position, see Run.bank_index) from the federates of build.json."""
    f = pd.DataFrame(federates)
    special = f[f["instance"] == bench.special]
    others = f[f["instance"] != bench.special]
    # chain: in the order of the chain's instances, banks in bank order; otherwise: in bank order, then by id
    order = {name: i for i, name in enumerate(bench.chain)}
    others = others.assign(rank=others["instance"].map(order).fillna(len(order)),
                           bank=others["bank_index"].fillna(-1)).sort_values(["rank", "bank", "id"])
    positions = pd.Series(range(len(others)), index=others["id"], dtype="int64")
    special_id = int(special["id"].iloc[0]) if len(special) else None
    if special_id is not None:
        positions[special_id] = -1
    return special_id, positions.sort_index()


def _read_csv(path):
    """A collector file as strings. The collector appends to <id>.csv, so repeated header rows are dropped."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    return df[df.iloc[:, 0] != df.columns[0]]


def _int64(column):
    """Signed integers, <NA> for empty fields. Older collector versions wrote negative values as unsigned 64-bit
    numbers."""
    def parse(s):
        if s == "":
            return pd.NA
        v = int(s)
        return v - 2**64 if v >= 2**63 else v

    values = column.map(parse)
    return values.astype("int64") if values.notna().all() else values.astype("Int64")


def _read_measurements(path):
    """The measurements with the column tardy: 0/1 per measurement (collector since 2026-12-10), <NA> for runs whose
    firmware did not send the flags."""
    df = _read_csv(path)
    out = df[MEASUREMENT_COLUMNS].apply(_int64)
    out["tardy"] = _int64(df["tardy"]) if "tardy" in df else pd.Series(pd.NA, index=df.index, dtype="Int64")
    return out


def _clock_rounds(df):
    rounds = df[df["seq"] != ""]
    out = rounds[CLOCK_COLUMNS].apply(_int64)
    out["result"] = rounds["result"]
    return out


def _concat(per_id, columns):
    """One table with an id column from tables per federate."""
    frames = [df.assign(id=i) for i, df in per_id.items() if len(df)]
    if not frames:
        return pd.DataFrame({c: pd.Series(dtype="int64") for c in columns})
    return pd.concat(frames, ignore_index=True)[columns]
