#!/usr/bin/env python3
"""Runs built benchmark configurations one after the other on the Lighthouse (Python standard library only).

Runs on the server in the Lighthouse network (192.168.0.1: it serves the updates, collects the results and runs the
native federates). The builds are made elsewhere (build_benchmark.sh on a laptop) and copied over. Needed on the
server, in any directory (Python >= 3.8, standard library only):
    run_benchmarks.py                  this script (scripts/ of lf-zephyr-uc-template)
    builds/<name>/                     the build directories: <id>.bin, build.json, native executables <id>-<federate>
                                       (dynamically linked against the build host's glibc: check that the server's is
                                       not older, e.g. with `objdump -T <exe> | grep GLIBC_`)
    metrics-collector, log-collector   the Go tools (--collector / --log-collector, METRICS_COLLECTOR / LOG_COLLECTOR,
                                       or in PATH)
    linc-updater + its private key     in --updater-dir (LINC_UPDATER_DIR); it runs there with `sudo -n` (TFTP port 69,
                                       so sudo must not ask for a password) and the flags of UPDATER_ARGS

    LINC_UPDATER_DIR=~/linc-updater ./run_benchmarks.py builds/T1.1-LatencyChain-* builds/T1.3-Star-n_receivers=15

The results go to ./results/<name> (--results), the logs of every run to ./run-logs/<run>/ (--logs).

Per build directory (from build_benchmark.sh):
 1. Pre-flight: every board of the build must run linc (answers linc's get-version request on UDP port 80). Boards of
    a previous run that is still going are waited for, at most --linc-wait (the task watchdog resets a board after
    900 s at the latest). A board that never answers stops the batch (or, with --keep-going, skips this run).
 2. Starts the metrics-collector (-build), the log-collector (network logs of the run) and the native federates of
    the build (e.g. the Star sender on this host).
 3. Updates the boards with linc-updater, one updater per contiguous range of ids (the ids in between, e.g. the
    skipped DLAN boards .14-.16, are not touched). A board is updated when the updater reports the transfer as
    complete and the board stops answering linc (it rebooted into the benchmark). Failed boards (still in linc after
    --update-timeout, or a failed transfer) are retried one by one, up to --retries times. A board that does not answer
    linc at all cannot be updated: the batch stops (the run could not start without it).
 4. Waits until the metrics-collector reports that all federates uploaded, then until every board runs linc again
    (each board reboots into linc after its upload). Without a complete upload, it waits until --run-timeout after the
    update (the task watchdog resets every board by then), so the next run starts on a clean federation.
 5. Stops the collectors and native federates and writes run.json-like status to <logs>/<run>/status.json and one
    line per run to <logs>/batch-<start>.log.

Everything a process prints goes to <logs>/<run>/<process>.log; the device logs to <logs>/<run>/<ip>.log.
"""

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOARD_PREFIX = "192.168.1."
LINC_PORT = 80
GET_VERSION = bytes([0x01, 0x00, 0x01])
WATCHDOG_S = 900  # TIMEOUT_SEC in src/lf_main.c: never fed, so every board is back in linc by then
# linc-updater as used on the Lighthouse server (besides -multi-binary, -firmware-path, -private-key-path, ids)
UPDATER_ARGS = ["-tftp=true", "-send-update-command=true", "-nonce-in-filename=true", "-send-tftp-retry-config=true",
                "-update-only-version", "11", "-run-from-dfu=true"]


def tool(env, name):
    """A Go tool of this repository: $env, else <template>/<name>/<name> if built there, else <name> in PATH."""
    if os.environ.get(env):
        return os.environ[env]
    local = ROOT / name / name
    return str(local) if local.exists() else name


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def linc_alive(ids, timeout=0.3, rounds=3):
    """The ids of the boards that answer linc's get-version request (one socket for all, a few rounds)."""
    alive = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        for _ in range(rounds):
            for i in set(ids) - alive:
                try:
                    s.sendto(GET_VERSION, (f"{BOARD_PREFIX}{i}", LINC_PORT))
                except OSError:
                    pass
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                try:
                    data, (ip, _) = s.recvfrom(64)
                except (socket.timeout, OSError):
                    break
                if data[:1] == GET_VERSION[:1] and ip.startswith(BOARD_PREFIX):
                    alive.add(int(ip.rsplit(".", 1)[1]))
            if alive >= set(ids):
                break
    return alive


def wait_linc(ids, deadline, what):
    """Waits until every board in ids runs linc or the deadline passes; returns the boards still missing."""
    missing = set(ids)
    last = None
    while missing:
        missing -= linc_alive(missing)
        if not missing or time.monotonic() >= deadline:
            break
        if missing != last:
            log(f"  {what}: waiting for {len(missing)} board(s) to run linc: {fmt_ids(missing)}")
            last = set(missing)
        time.sleep(5)
    return missing


def fmt_ids(ids):
    return ", ".join(str(i) for i in sorted(ids)) if len(ids) <= 12 else f"{len(ids)} boards"


def ranges(ids):
    """Contiguous ranges of the sorted ids, e.g. [13, 17, 18, 19] -> [(13, 13), (17, 19)]."""
    out = []
    for i in sorted(ids):
        if out and i == out[-1][1] + 1:
            out[-1] = (out[-1][0], i)
        else:
            out.append((i, i))
    return out


class Proc:
    """A background process with its output in a log file."""

    def __init__(self, name, cmd, logdir, cwd=None):
        self.name, self.path = name, logdir / f"{name}.log"
        self.file = open(self.path, "ab")
        self.p = subprocess.Popen(cmd, stdout=self.file, stderr=subprocess.STDOUT, cwd=cwd, start_new_session=True)

    def text(self):
        return self.path.read_text(errors="replace")

    def running(self):
        return self.p.poll() is None

    def stop(self, timeout=5):
        if self.running():
            os.killpg(self.p.pid, signal.SIGINT)
            try:
                self.p.wait(timeout)
            except subprocess.TimeoutExpired:
                os.killpg(self.p.pid, signal.SIGKILL)
                self.p.wait()
        self.file.close()


class SudoProc(Proc):
    """A process run with `sudo -n` (linc-updater opens the TFTP port 69). It runs as root, so it is signalled with
    sudo kill, by the pid it writes to a file in the log directory."""

    def __init__(self, name, cmd, logdir, cwd=None):
        self.pidfile = logdir / f"{name}.pid"
        script = 'echo $$ > "$0"; exec "$@"'
        super().__init__(name, ["sudo", "-n", "sh", "-c", script, str(self.pidfile.resolve()), *cmd], logdir, cwd)

    def _kill(self, sig):
        try:
            pid = self.pidfile.read_text().strip()
        except OSError:
            return
        subprocess.run(["sudo", "-n", "kill", f"-{sig}", pid], stderr=subprocess.DEVNULL)

    def stop(self, timeout=5):
        if self.running():
            self._kill("INT")
            try:
                self.p.wait(timeout)
            except subprocess.TimeoutExpired:
                self._kill("KILL")
                self.p.wait()
        self.file.close()


def updater_cmd(args, build_dir, lo, hi):
    """linc-updater as on the Lighthouse server; only the firmware path and the id range change per call."""
    return [args.updater, "-multi-binary=true", "-firmware-path", str(build_dir.resolve()),
            "-private-key-path", args.private_key, "-limit-id-lower", str(lo), "-limit-id-upper", str(hi),
            *args.updater_arg]


COMPLETE = re.compile(r"\[ID: (\d+) \|[^\]]*\] Update transfer complete")
NO_LINC = re.compile(r"\[ID: (\d+)\] (?:error|Error)")
SKIPPED = re.compile(r"\[ID: (\d+)\] \(Version \d+\) Skipping update")  # linc version != -update-only-version


def update_range(args, build_dir, logdir, lo, hi, attempt):
    """One linc-updater for the ids lo..hi: returns (updated, failed, unreachable)."""
    ids = set(range(lo, hi + 1))
    name = f"linc-updater-{lo}-{hi}" + (f"-retry{attempt}" if attempt else "")
    proc = SudoProc if args.sudo else Proc
    p = proc(name, updater_cmd(args, build_dir, lo, hi), logdir, cwd=args.updater_dir)
    deadline = time.monotonic() + args.update_timeout
    updated, unreachable = set(), set()
    try:
        while time.monotonic() < deadline and p.running():
            time.sleep(2)
            out = p.text()
            complete = {int(m) for m in COMPLETE.findall(out)} & ids
            # no linc answer to the updater, or a linc version the updater skips: retrying does not help
            unreachable = {int(m) for m in NO_LINC.findall(out) + SKIPPED.findall(out)} & ids - complete
            # transferred and rebooted into the benchmark (no longer answering linc)
            pending = complete - updated
            if pending:
                updated |= pending - linc_alive(pending, rounds=2)
            if updated | unreachable >= ids:
                break
        if not p.running():
            log(f"  {name} exited early, see {p.path}")
    finally:
        # Give the last boards a moment to report their status to the updater before it stops.
        time.sleep(2)
        p.stop()
    failed = ids - updated - unreachable
    return updated, failed, unreachable


def update_boards(args, build_dir, logdir, ids, status):
    """Updates all boards; returns the boards that could not be updated."""
    failed, unreachable = set(), set()
    for lo, hi in ranges(ids):
        log(f"  updating {lo}..{hi}")
        _, f, u = update_range(args, build_dir, logdir, lo, hi, 0)
        failed |= f
        unreachable |= u
    for attempt in range(1, args.retries + 1):
        if not failed:
            break
        log(f"  retry {attempt}: {fmt_ids(failed)}")
        status["retried"] = sorted(set(status["retried"]) | failed)
        still = set()
        for i in sorted(failed):
            if i not in linc_alive([i]):  # booted the benchmark after all, or hangs
                status["notes"].append(f"{i}: not in linc before retry {attempt} (counted as updated)")
                continue
            _, f, u = update_range(args, build_dir, logdir, i, i, attempt)
            still |= f
            unreachable |= u
        failed = still
    return failed, unreachable


def zephyr_ids(info):
    return [f["id"] for f in info["federates"] if f.get("platform", "zephyr") == "zephyr"]


def start_natives(info, build_dir, logdir):
    procs = []
    for f in info["federates"]:
        if f.get("platform") != "native":
            continue
        exe = build_dir / f"{f['id']}-{f['federate']}"
        if not exe.exists():
            raise SystemExit(f"native federate {exe} not found")
        procs.append(Proc(f"{f['ip']}-native", [str(exe.resolve())], logdir, cwd=logdir))
        log(f"  started native federate {f['federate']} ({exe.name})")
    return procs


def run_one(args, build_dir, batch_log):
    info = json.loads((build_dir / "build.json").read_text())
    name, ids = info["name"], zephyr_ids(info)
    started = datetime.now()
    logdir = Path(args.logs) / f"{name}-{started:%Y%m%dT%H%M%S}"
    logdir.mkdir(parents=True)
    status = {"build": name, "build_id": info["build_id"], "started": started.isoformat(timespec="seconds"),
              "boards": len(ids), "retried": [], "notes": []}
    log(f"=== {name}: {len(ids)} boards ({fmt_ids(ids)}), {len(info['federates']) - len(ids)} native")

    missing = wait_linc(ids, time.monotonic() + args.linc_wait, "pre-flight")
    if missing:
        status.update(result="not started", missing_linc=sorted(missing))
        return finish(status, logdir, batch_log, f"boards not in linc: {fmt_ids(missing)}")

    procs = [Proc("metrics-collector", [args.collector, "-build", str(build_dir.resolve()), "-results",
                                        str(Path(args.results).resolve())], logdir)]
    if args.log_collector:
        procs.append(Proc("log-collector", [args.log_collector, "-dir", str(logdir.resolve())], logdir))
    try:
        time.sleep(1)
        procs += start_natives(info, build_dir, logdir)
        t_update = time.monotonic()
        failed, unreachable = update_boards(args, build_dir, logdir, ids, status)
        status["update_s"] = round(time.monotonic() - t_update)
        if failed or unreachable:
            status.update(update_failed=sorted(failed), unreachable=sorted(unreachable))
            log(f"  update failed: {fmt_ids(failed | unreachable)}; the federation cannot start without them")
        else:
            log(f"  all {len(ids)} boards updated in {status['update_s']} s")

        # The run: until all federates uploaded (or the watchdog has reset every board).
        deadline = t_update + args.run_timeout
        collector = procs[0]
        done = re.compile(r"All \d+ federates of .* uploaded")
        while time.monotonic() < deadline and not (failed or unreachable):
            if done.search(collector.text()):
                break
            time.sleep(5)
        complete = bool(done.search(collector.text()))
        status["run_s"] = round(time.monotonic() - t_update)
        log(f"  {'all federates uploaded' if complete else 'results incomplete'} after {status['run_s']} s")
        back = wait_linc(ids, max(deadline, time.monotonic()) + 60, "after the run")
        status.update(result="complete" if complete else "incomplete", not_back_in_linc=sorted(back))
        m = re.findall(r"(\d+)/(\d+) federates uploaded, waiting for (.*)", collector.text())
        if not complete and m:
            status["waiting_for"] = m[-1][2]
    finally:
        for p in reversed(procs):
            p.stop()
    stop = bool(status.get("unreachable") or status.get("not_back_in_linc"))
    return finish(status, logdir, batch_log, "", stop)


def finish(status, logdir, batch_log, reason, stop=True):
    if reason:
        status["notes"].append(reason)
    (logdir / "status.json").write_text(json.dumps(status, indent=2) + "\n")
    line = f"{status['started']} {status['build']}: {status['result']}" + (f" ({reason})" if reason else "")
    if status.get("retried"):
        line += f", retried {fmt_ids(status['retried'])}"
    with open(batch_log, "a") as f:
        f.write(line + "\n")
    log(line)
    return not stop


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("builds", nargs="+", type=Path, help="build directories of build_benchmark.sh, run in this order")
    ap.add_argument("--results", default="results", help="base directory of the results (metrics-collector -results)")
    ap.add_argument("--logs", default="run-logs", help="base directory of the logs of every run")
    ap.add_argument("--collector", default=tool("METRICS_COLLECTOR", "metrics-collector"),
                    help="metrics-collector binary (env METRICS_COLLECTOR; default: next to this script's template "
                         "directory, else in PATH)")
    ap.add_argument("--log-collector", default=tool("LOG_COLLECTOR", "log-collector"),
                    help="network log collector (env LOG_COLLECTOR), '' to not start one (e.g. if one runs already "
                         "on port 59072)")
    ap.add_argument("--updater-dir", default=os.environ.get("LINC_UPDATER_DIR", "."),
                    help="directory of linc-updater and its key (env LINC_UPDATER_DIR); the updater runs there")
    ap.add_argument("--updater", default="./linc-updater", help="linc-updater, relative to --updater-dir")
    ap.add_argument("--private-key", default="linc-boot-private-key.pem", help="relative to --updater-dir")
    ap.add_argument("--no-sudo", dest="sudo", action="store_false",
                    help="run linc-updater without sudo (it needs root for the TFTP port 69)")
    ap.add_argument("--updater-arg", action="append", default=None,
                    help="argument for linc-updater, repeatable; replaces the defaults " + " ".join(UPDATER_ARGS))
    ap.add_argument("--update-timeout", type=float, default=180, help="seconds for one updater (range or retry)")
    ap.add_argument("--retries", type=int, default=2, help="retries per board whose update failed")
    ap.add_argument("--run-timeout", type=float, default=WATCHDOG_S + 30,
                    help="seconds after the update start until the run is given up (the watchdog has reset every "
                         "board by then)")
    ap.add_argument("--linc-wait", type=float, default=WATCHDOG_S + 60,
                    help="seconds to wait for boards that are not in linc before a run")
    ap.add_argument("--keep-going", action="store_true",
                    help="continue with the next build when a board is missing (default: stop the batch)")
    args = ap.parse_args()
    if args.updater_arg is None:
        args.updater_arg = UPDATER_ARGS
    if not (Path(args.updater_dir) / args.updater).exists():
        ap.error(f"{args.updater} not found in {args.updater_dir} (set --updater-dir or LINC_UPDATER_DIR)")
    for t in (args.collector, args.log_collector):
        if t and not Path(t).exists() and not shutil.which(t):
            ap.error(f"{t} not found (see --help)")
    for b in args.builds:
        if not (b / "build.json").exists():
            ap.error(f"{b} has no build.json")

    Path(args.logs).mkdir(parents=True, exist_ok=True)
    batch_log = Path(args.logs) / f"batch-{datetime.now():%Y%m%dT%H%M%S}.log"
    log(f"{len(args.builds)} build(s); summary in {batch_log}")
    for i, b in enumerate(args.builds):
        ok = run_one(args, b, batch_log)
        if not ok and not args.keep_going and i + 1 < len(args.builds):
            log(f"stopping the batch (boards missing); remaining: {' '.join(str(x) for x in args.builds[i + 1:])}")
            sys.exit(1)
    log("batch done")


if __name__ == "__main__":
    main()
