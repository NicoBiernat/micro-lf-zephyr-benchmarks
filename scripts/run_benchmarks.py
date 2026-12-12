#!/usr/bin/env python3
"""Runs built benchmark configurations one after the other on the Lighthouse (Python standard library only).

Runs on the server in the Lighthouse network (192.168.0.1: it serves the updates, collects the results and runs the
native federates). The builds are made elsewhere (build_benchmark.sh on a laptop) and copied over. Needed on the
server, in any directory (Python >= 3.8, standard library only):
    run_benchmarks.py                  this script (scripts/ of lf-zephyr-uc-template)
    builds/<name>/                     the build directories: <id>.bin, build.json, native executables <id>-<federate>
                                       (dynamically linked against the build host's glibc: check that the server's is
                                       not older, e.g. with `objdump -T <exe> | grep GLIBC_`)
    metrics-collector, log-collector,  next to this script by default (--collector, --log-collector, --updater,
    linc-updater,                      --private-key to use other paths). linc-updater runs in its own directory with
    linc-boot-private-key.pem          `sudo -n` (TFTP port 69, so sudo must not ask for a password) and the flags of
                                       UPDATER_ARGS

    ./run_benchmarks.py builds/T1.1-LatencyChain-* builds/T1.3-Star-n_receivers=15

The results go to ./results/<name> (--results), the logs of every run to ./run-logs/<run>/ (--logs).

Placement: a federate's LF address and its board (controller id, linc address 192.168.1.<id>) are separate (see
placement in scripts/benchmark_config.py). A pinned federate (LF address 192.168.1.<id>, programs with lamps and
builds before placement existed) runs on controller <id>. A free federate (192.168.2.<k>) runs on controller <k> if
that board is in the pool and runs linc, otherwise on a spare: the lowest pool board that runs linc and that no other
federate wants. The pool is --boards without --exclude (default 13-131 without the DLAN boards 14-16), so a dead board
only needs `--exclude <id>` (or nothing: it is replaced by a spare automatically). The placement is written to
<logs>/<run>/placement.json and to the results directory of the run.

Per build directory (from build_benchmark.sh):
 1. Pre-flight and placement: every pinned board must run linc (answers linc's get-version request on UDP port 80).
    Boards of a previous run that is still going are waited for, at most --linc-wait (the task watchdog resets a board
    after 3600 s at the latest, --stop stops it right away); the preferred boards of free federates at most --spare-wait, then they are replaced by
    spares. A missing pinned board or too few boards stop the batch (or, with --keep-going, skip this run).
 2. Starts the metrics-collector (-build), the log-collector (network logs of the run) and the native federates of
    the build (e.g. the Star sender on this host).
 3. Updates all boards of the run with one linc-updater, so they get the update command at the same time and the
    startup does not depend on the placement. The updater serves <id>.bin by controller id and updates exactly the
    controllers that have one (linc-updater since 2026-12-10; older ones are refused), so the binaries are copied to
    <logs>/<run>/firmware/<controller>.bin first (removed after the update). A board is updated when the updater reports the transfer as
    complete and the board stops answering linc (it rebooted into the benchmark). Failed boards (still in linc after
    --update-timeout, or a failed transfer) are retried together, up to --retries times. A board that does not answer
    linc at all cannot be updated: the batch stops (the run could not start without it).
 4. Waits until the metrics-collector reports that all federates uploaded, then until every board runs linc again
    (each board reboots into linc after its upload). Without a complete upload by the run timeout (the build's LF timeout
    plus a margin, see --run-timeout), it stops the federation remotely and waits until the boards are back in linc,
    so the next run starts on a clean federation.
 5. Stops the collectors and native federates and writes run.json-like status to <logs>/<run>/status.json and one
    line per run to <logs>/batch-<start>.log.

Ctrl-C during a run stops the federation (remote stop, see src/remote_stop.h): a stop packet to every board of the
run (boards that have not started yet reboot right away), SIGINT to the native federates (which then request the
shutdown of the federation, too), then it waits until the boards are back in linc (they upload what they measured
so far) and stops the batch. The stop is repeated every 2 s until the boards are back, for boards that were still
booting. Ctrl-C again only stops the waiting; the processes are always stopped. A federation started otherwise (e.g.
a demo whose runner was killed) is stopped with `./run_benchmarks.py --stop builds/<name>` (repeated for 30 s).
The run's status (result "stopped") is in <logs>/<run>/status.json.

Everything a process prints goes to <logs>/<run>/<process>.log; the device logs to <logs>/<run>/<ip>.log.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BOARD_PREFIX = "192.168.1."
LINC_PORT = 80
GET_VERSION = bytes([0x01, 0x00, 0x01])
REMOTE_STOP_PORT = 7777  # src/remote_stop.h
REMOTE_STOP_MAGIC = b"LF-REMOTE-STOP-v1"
REMOTE_STOP_TIMEOUT_S = 15  # a board reboots at the latest this long after a stop that it did not finish
WATCHDOG_S = 3600  # TIMEOUT_SEC in src/lf_main.c: never fed, so every board is back in linc by then
OLD_WATCHDOG_S = 900  # TIMEOUT_SEC of the builds before 2026-12-10
# A run is given up (and stopped remotely) this long after the update started plus the LF timeout of the build:
# update (≤ 40 s), boot and startup (≤ 35 s), shutdown and upload, with margin.
RUN_MARGIN_S = 180
# linc-updater as used on the Lighthouse server (besides -multi-binary, -firmware-path, -private-key-path, ids)
UPDATER_ARGS = ["-tftp=true", "-send-update-command=true", "-nonce-in-filename=true", "-send-tftp-retry-config=true",
                "-update-only-version", "11", "-run-from-dfu=true"]


HERE = Path(__file__).resolve().parent  # the tools and the key are expected next to this script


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


def run_timeout(args, info):
    """Seconds after the update start until a run is given up: --run-timeout, else the LF timeout of the build (build
    key timeout) + RUN_MARGIN_S; builds without the key: the 900-s watchdog of their time."""
    if args.run_timeout is not None:
        return args.run_timeout
    t = str(info.get("config", {}).get("timeout", "")).strip()
    m = re.fullmatch(r"(\d+)\s*(ms|s|min|h)", t)
    if not m:
        return OLD_WATCHDOG_S + 30
    return int(m.group(1)) * {"ms": 1e-3, "s": 1, "min": 60, "h": 3600}[m.group(2)] + RUN_MARGIN_S


def send_stop(ips, rounds=3):
    """Remote stop: the stop packet to every address (the LF address of a board), a few times in case one is lost."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for r in range(rounds):
            if r:
                time.sleep(0.1)
            for ip in ips:
                try:
                    s.sendto(REMOTE_STOP_MAGIC, (ip, REMOTE_STOP_PORT))
                except OSError as e:
                    log(f"  stop to {ip} failed: {e}")


def stop_until_back(ips, ids, deadline):
    """Sends the stop every 2 s until every board in ids (controller ids) runs linc again or the deadline passes, so
    boards that were still booting when the first stop went out get it, too. Returns the boards still missing."""
    missing, last = set(ids), None
    while True:
        send_stop(ips, rounds=1)
        missing -= linc_alive(missing, rounds=1)
        if not missing or time.monotonic() >= deadline:
            return missing
        if missing != last:
            log(f"  after the stop: waiting for {len(missing)} board(s) to run linc: {fmt_ids(missing)}")
            last = set(missing)
        time.sleep(2)


class NoInterrupt:
    """Ignores Ctrl-C (SIGINT) inside the block, e.g. while processes are stopped: an interrupted cleanup would leave
    them running (linc-updater runs as root in its own session and keeps TFTP port 69)."""

    def __enter__(self):
        self.previous = signal.signal(signal.SIGINT, signal.SIG_IGN)

    def __exit__(self, *exc):
        signal.signal(signal.SIGINT, self.previous)
        return False


def fmt_ids(ids):
    return ", ".join(str(i) for i in sorted(ids)) if len(ids) <= 12 else f"{len(ids)} boards"


def fmt_ranges(ids):
    """e.g. 13,17-100,102-131"""
    return ",".join(f"{lo}-{hi}" if hi > lo else str(lo) for lo, hi in ranges(ids))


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

    def __init__(self, name, cmd, logdir, cwd=None, stop_timeout=5):
        self.name, self.path, self.stop_timeout = name, logdir / f"{name}.log", stop_timeout
        self.file = open(self.path, "ab")
        self.p = subprocess.Popen(cmd, stdout=self.file, stderr=subprocess.STDOUT, cwd=cwd, start_new_session=True)

    def text(self):
        return self.path.read_text(errors="replace")

    def running(self):
        return self.p.poll() is None

    def stop(self, timeout=None):
        timeout = self.stop_timeout if timeout is None else timeout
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


def updater_cmd(args, fw_dir, ids):
    """linc-updater as on the Lighthouse server. In multi-binary mode it updates exactly the controllers that have a
    <id>.bin in fw_dir (linc-updater since 2026-12-10); the id limits are only a second filter."""
    return [args.updater, "-multi-binary=true", "-firmware-path", str(fw_dir.resolve()),
            "-private-key-path", args.private_key, "-limit-id-lower", str(min(ids)), "-limit-id-upper", str(max(ids)),
            *args.updater_arg]


# Help text of linc-updater's -limit-id-lower since it takes the ids from the <id>.bin files (an older updater would
# send the update command to every board in min..max, also to boards that are not in the run).
UPDATER_IDS_FROM_BINARIES = "filter on the ids of the <id>.bin files"


def check_updater(updater):
    """Stops if linc-updater is too old to take the ids from the <id>.bin files."""
    out = subprocess.run([updater, "-h"], capture_output=True, text=True, timeout=10)
    if UPDATER_IDS_FROM_BINARIES not in out.stdout + out.stderr:
        raise SystemExit(f"{updater} is too old: it must take the ids from the <id>.bin files (linc branch "
                         "linc-updater-ids-from-binaries, 2026-12-10)")


COMPLETE = re.compile(r"\[ID: (\d+) \|[^\]]*\] Update transfer complete")
NO_LINC = re.compile(r"\[ID: (\d+)\] (?:error|Error)")
# linc answered with its version: the board is reachable, even if one command attempt failed afterwards (the updater
# retries, e.g. "connection refused" while the board is not ready yet)
STARTED = re.compile(r"\[ID: (\d+)\] \(Version: \d+\) Starting update")
SKIPPED = re.compile(r"\[ID: (\d+)\] \(Version \d+\) Skipping update")  # linc version != -update-only-version


def update_set(args, fw_dir, logdir, ids, attempt):
    """One linc-updater for the controllers that have a <id>.bin in fw_dir (= ids), all at the same time: returns
    (updated, failed, unreachable)."""
    ids = set(ids)
    name = "linc-updater" + (f"-retry{attempt}" if attempt else "")
    proc = SudoProc if args.sudo else Proc
    p = proc(name, updater_cmd(args, fw_dir, ids), logdir, cwd=args.updater_dir)
    deadline = time.monotonic() + args.update_timeout
    updated, unreachable = set(), set()
    try:
        while time.monotonic() < deadline and p.running():
            time.sleep(2)
            out = p.text()
            complete = {int(m) for m in COMPLETE.findall(out)} & ids
            # no linc answer to the updater, or a linc version the updater skips: retrying does not help
            started = {int(m) for m in STARTED.findall(out)}
            unreachable = ({int(m) for m in NO_LINC.findall(out)} - started | {int(m) for m in SKIPPED.findall(out)}) \
                & ids - complete
            # transferred and rebooted into the benchmark (no longer answering linc)
            pending = complete - updated
            if pending:
                updated |= pending - linc_alive(pending, rounds=2)
            if updated | unreachable >= ids:
                break
        if not p.running():
            log(f"  {name} exited early, see {p.path}")
    finally:
        with NoInterrupt():
            # Give the last boards a moment to report their status to the updater before it stops.
            time.sleep(2)
            p.stop()
    failed = ids - updated - unreachable
    return updated, failed, unreachable


def update_boards(args, staging, logdir, ids, status):
    """Updates all boards of the run with one updater (staging holds exactly their <controller>.bin), so they all get
    the update command at the same time; failed boards are retried together. Returns the boards that could not be
    updated."""
    log(f"  updating {fmt_ranges(ids)}")
    _, failed, unreachable = update_set(args, staging, logdir, ids, 0)
    for attempt in range(1, args.retries + 1):
        if not failed:
            break
        log(f"  retry {attempt}: {fmt_ids(failed)}")
        status["retried"] = sorted(set(status["retried"]) | failed)
        retry = set()
        for i in sorted(failed):
            if i not in linc_alive([i]):  # booted the benchmark after all, or hangs
                status["notes"].append(f"{i}: not in linc before retry {attempt} (counted as updated)")
            else:
                retry.add(i)
        if not retry:
            break
        retry_dir = staging / f"retry{attempt}"
        retry_dir.mkdir()
        for i in retry:
            shutil.copyfile(staging / f"{i}.bin", retry_dir / f"{i}.bin")
        _, failed, u = update_set(args, retry_dir, logdir, retry, attempt)
        unreachable |= u
    return failed, unreachable


def zephyr_ids(info):
    """LF ids (last byte of the LF address = name of the binary <id>.bin) of the Zephyr federates."""
    return [f["id"] for f in info["federates"] if f.get("platform", "zephyr") == "zephyr"]


def parse_ids(text):
    """Controller ids from e.g. "13-131" or "14-16,101" ('' = none)."""
    ids = set()
    for part in filter(None, (p.strip() for p in text.split(","))):
        lo, _, hi = part.partition("-")
        if not lo.isdigit() or (hi and not hi.isdigit()):
            raise argparse.ArgumentTypeError(f"not an id or range of ids: {part}")
        ids |= set(range(int(lo), int(hi or lo) + 1))
    return ids


def place(feds, pool, alive):
    """Placement {LF id: controller id} of the Zephyr federates (see the module doc). feds: build.json federates;
    pool: allowed controllers; alive: controllers that run linc. Raises ValueError if it is not possible."""
    placement = {}
    pinned = [f["id"] for f in feds if f.get("pinned", True)]  # builds before placement existed are pinned
    free = sorted(f["id"] for f in feds if not f.get("pinned", True))
    if missing := [i for i in pinned if i not in alive]:
        raise ValueError(f"pinned boards not in linc: {fmt_ids(missing)}")
    placement.update({i: i for i in pinned})
    wanted = {k for k in free if k in pool and k in alive and k not in placement.values()}
    placement.update({k: k for k in sorted(wanted)})
    spares = sorted((pool & alive) - set(placement.values()) - set(free))
    rest = [k for k in free if k not in placement]
    if len(rest) > len(spares):
        raise ValueError(f"{len(feds)} federates, but only {len(placement) + len(spares)} boards in the pool run linc")
    placement.update(dict(zip(rest, spares)))
    return placement


def stage_firmware(build_dir, staging, placement):
    """<staging>/<controller>.bin: the binary of the federate placed on that controller (the updater serves <id>.bin
    by controller id)."""
    staging.mkdir(parents=True, exist_ok=True)
    for lf_id, controller in placement.items():
        shutil.copyfile(build_dir / f"{lf_id}.bin", staging / f"{controller}.bin")


def start_natives(info, build_dir, logdir):
    procs = []
    for f in info["federates"]:
        if f.get("platform") != "native":
            continue
        exe = build_dir / f"{f['id']}-{f['federate']}"
        if not exe.exists():
            raise SystemExit(f"native federate {exe} not found")
        # SIGINT requests the shutdown of the federation (lf_main_posix.c): give it time to end and upload.
        procs.append(Proc(f"{f['ip']}-native", [str(exe.resolve())], logdir, cwd=logdir,
                          stop_timeout=REMOTE_STOP_TIMEOUT_S + 15))
        log(f"  started native federate {f['federate']} ({exe.name})")
    return procs


def plan_boards(args, feds):
    """Waits for the boards the federates prefer (pinned: --linc-wait, free: --spare-wait) and places them.
    Returns (placement, reason why not)."""
    pinned = {f["id"] for f in feds if f.get("pinned", True)}
    preferred = {f["id"] for f in feds if not f.get("pinned", True)} & args.pool
    now = time.monotonic()
    missing = wait_linc(pinned, now + args.linc_wait, "pre-flight (pinned)")
    if missing:
        return None, f"pinned boards not in linc: {fmt_ids(missing)}"
    wait_linc(preferred, now + args.spare_wait, "pre-flight")
    try:
        return place(feds, args.pool, linc_alive(args.pool)), ""
    except ValueError as e:
        return None, str(e)


def results_dir(collector, timeout=10):
    """The results directory the metrics-collector writes to (from its output)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if m := re.search(r"Writing results to (.+)", collector.text()):
            return Path(m.group(1).strip())
        time.sleep(0.5)
    return None


def run_one(args, build_dir, batch_log):
    info = json.loads((build_dir / "build.json").read_text())
    name = info["name"]
    feds = [f for f in info["federates"] if f.get("platform", "zephyr") == "zephyr"]
    started = datetime.now()
    logdir = Path(args.logs) / f"{name}-{started:%Y%m%dT%H%M%S}"
    logdir.mkdir(parents=True)
    status = {"build": name, "build_id": info["build_id"], "started": started.isoformat(timespec="seconds"),
              "boards": len(feds), "retried": [], "notes": []}
    log(f"=== {name}: {len(feds)} boards, {len(info['federates']) - len(feds)} native")

    placement, reason = plan_boards(args, feds)
    if placement is None:
        status.update(result="not started")
        return finish(status, logdir, batch_log, reason)
    ids = set(placement.values())  # controller ids from here on
    moved = {k: c for k, c in placement.items() if k != c}
    status["placement"] = {str(k): c for k, c in sorted(placement.items())}
    log(f"  boards {fmt_ids(ids)}" + (f"; on spares: {', '.join(f'{k}->{c}' for k, c in sorted(moved.items()))}"
                                      if moved else ""))
    placement_json = json.dumps({"federates": [{"id": f["id"], "ip": f["ip"], "federate": f["federate"],
                                                "controller": placement[f["id"]], "pinned": f.get("pinned", True)}
                                               for f in feds]}, indent=2) + "\n"
    (logdir / "placement.json").write_text(placement_json)
    staging = logdir / "firmware"
    stage_firmware(build_dir, staging, placement)

    natives = []
    procs = [Proc("metrics-collector", [args.collector, "-build", str(build_dir.resolve()), "-results",
                                        str(Path(args.results).resolve())], logdir)]
    if args.log_collector:
        procs.append(Proc("log-collector", [args.log_collector, "-dir", str(logdir.resolve())], logdir))
    try:
        time.sleep(1)
        if (res := results_dir(procs[0])) is not None and res.is_dir():
            (res / "placement.json").write_text(placement_json)
        else:
            status["notes"].append("results directory unknown: placement.json only in the log directory")
        natives = start_natives(info, build_dir, logdir)
        procs += natives
        t_update = time.monotonic()
        failed, unreachable = update_boards(args, staging, logdir, ids, status)
        shutil.rmtree(staging, ignore_errors=True)
        status["update_s"] = round(time.monotonic() - t_update)
        if failed or unreachable:
            status.update(update_failed=sorted(failed), unreachable=sorted(unreachable))
            log(f"  update failed: {fmt_ids(failed | unreachable)}; the federation cannot start without them")
        else:
            log(f"  all {len(ids)} boards updated in {status['update_s']} s")

        # The run: until all federates uploaded, at most the LF timeout of the build + RUN_MARGIN_S (then the
        # federation is stopped remotely).
        timeout_s = run_timeout(args, info)
        deadline = t_update + timeout_s
        collector = procs[0]
        done = re.compile(r"All \d+ federates of .* uploaded")
        while time.monotonic() < deadline and not (failed or unreachable):
            if done.search(collector.text()):
                break
            time.sleep(5)
        complete = bool(done.search(collector.text()))
        if not complete and not (failed or unreachable):
            log(f"  no complete upload {round(timeout_s)} s after the update: stopping the federation (remote stop)")
            status["notes"].append(f"run timeout ({round(timeout_s)} s): remote stop")
            stop_until_back([f["ip"] for f in feds], ids, time.monotonic() + REMOTE_STOP_TIMEOUT_S + 60)
            time.sleep(2)  # the last uploads reach the collector
            complete = bool(done.search(collector.text()))
        status["run_s"] = round(time.monotonic() - t_update)
        log(f"  {'all federates uploaded' if complete else 'results incomplete'} after {status['run_s']} s")
        back = wait_linc(ids, max(deadline, time.monotonic()) + 60, "after the run")
        status.update(result="complete" if complete else "incomplete", not_back_in_linc=sorted(back))
        m = re.findall(r"(\d+)/(\d+) federates uploaded, waiting for (.*)", collector.text())
        if not complete and m:
            status["waiting_for"] = m[-1][2]
    except KeyboardInterrupt:
        status["result"] = "stopped"
        status["run_s"] = round(time.monotonic() - t_update) if "update_s" in status else None
        log("  Ctrl-C: stopping the federation (Ctrl-C again to stop waiting for the boards)")
        ips = [f["ip"] for f in feds]
        send_stop(ips)
        with NoInterrupt():
            for p in natives:
                p.stop()  # SIGINT, then waits until the native federate has shut down and uploaded
        try:
            back = stop_until_back(ips, ids, time.monotonic() + REMOTE_STOP_TIMEOUT_S + 60)
            time.sleep(2)  # the last uploads reach the collector
        except KeyboardInterrupt:
            back = ids - linc_alive(ids, rounds=1)
            status["notes"].append("stopped waiting for the boards (second Ctrl-C)")
        status["not_back_in_linc"] = sorted(back)
        if back:
            log(f"  not back in linc: {fmt_ids(back)}; to send the stop again: "
                f"./run_benchmarks.py --stop {shlex.quote(str(build_dir))}")
    finally:
        with NoInterrupt():
            for p in reversed(procs):
                p.stop()
    if status.get("result") == "stopped":
        finish(status, logdir, batch_log, "stopped with Ctrl-C")
        raise KeyboardInterrupt
    stop = bool(status.get("unreachable") or status.get("not_back_in_linc"))
    return finish(status, logdir, batch_log, "", stop)


def stop_builds(builds, repeat_s):
    """--stop: stops the federations of these builds, wherever they were started (stop packet to the boards, SIGINT
    to the native federates of the build on this host). The stop is repeated every 2 s for repeat_s seconds, for
    boards that are still booting (the boards of the build are not known here: placement is up to the runner)."""
    ips = []
    for b in builds:
        info = json.loads((b / "build.json").read_text())
        build_ips = [f["ip"] for f in info["federates"] if f.get("platform", "zephyr") == "zephyr"]
        ips += build_ips
        log(f"{info['name']}: stop to {len(build_ips)} board(s)")
        send_stop(build_ips)
        for f in info["federates"]:
            if f.get("platform") == "native":
                exe = str((b / f"{f['id']}-{f['federate']}").resolve())
                if subprocess.run(["pkill", "-INT", "-x", "-f", exe]).returncode == 0:
                    log(f"  SIGINT to native federate {f['federate']}")
    end = time.monotonic() + repeat_s
    try:
        while time.monotonic() < end:
            time.sleep(2)
            send_stop(ips, rounds=1)
    except KeyboardInterrupt:
        pass
    log(f"the boards reboot into linc after their upload, at the latest {REMOTE_STOP_TIMEOUT_S} s after their stop")


def running_updaters():
    """linc-updater processes of anyone (e.g. left over by an interrupted run): they keep TFTP port 69."""
    out = subprocess.run(["pgrep", "-a", "-x", "linc-updater"], capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line.strip()]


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
    ap.add_argument("--collector", default=str(HERE / "metrics-collector"), help="metrics-collector binary")
    ap.add_argument("--log-collector", default=str(HERE / "log-collector"),
                    help="network log collector, '' to not start one (e.g. if one runs already on port 59072)")
    ap.add_argument("--updater", default=str(HERE / "linc-updater"), help="linc-updater binary (runs in its directory)")
    ap.add_argument("--private-key", default=str(HERE / "linc-boot-private-key.pem"),
                    help="private key of linc-boot updates")
    ap.add_argument("--no-sudo", dest="sudo", action="store_false",
                    help="run linc-updater without sudo (it needs root for the TFTP port 69)")
    ap.add_argument("--updater-arg", action="append", default=None,
                    help="argument for linc-updater, repeatable; replaces the defaults " + " ".join(UPDATER_ARGS))
    ap.add_argument("--update-timeout", type=float, default=180, help="seconds for one updater (all boards, or a retry)")
    ap.add_argument("--retries", type=int, default=2, help="retries per board whose update failed")
    ap.add_argument("--run-timeout", type=float, default=None,
                    help="seconds after the update start until the run is given up and stopped remotely (default: "
                         f"the build's LF timeout + {RUN_MARGIN_S} s; builds without a timeout key: "
                         f"{OLD_WATCHDOG_S + 30} s)")
    ap.add_argument("--linc-wait", type=float, default=300,
                    help="seconds to wait for boards that are not in linc before a run (a hung board of an earlier "
                         f"run comes back after the {WATCHDOG_S} s watchdog at the latest; stop it with --stop)")
    ap.add_argument("--boards", type=parse_ids, default=parse_ids("13-131"),
                    help="controller ids the federates may run on (default 13-131)")
    ap.add_argument("--exclude", type=parse_ids, default=parse_ids("14-16"),
                    help="controller ids never used, e.g. 14-16,101 (default 14-16: the DLAN boards)")
    ap.add_argument("--spare-wait", type=float, default=30,
                    help="seconds to wait for the preferred board of a free federate before using a spare")
    ap.add_argument("--stop", action="store_true",
                    help="only stop the running federations of these builds (Ctrl-C of a run does the same)")
    ap.add_argument("--stop-repeat", type=float, default=30,
                    help="with --stop: seconds to repeat the stop, for boards that are still booting (default 30)")
    ap.add_argument("--keep-going", action="store_true",
                    help="continue with the next build when a board is missing (default: stop the batch)")
    args = ap.parse_args()
    if args.stop:
        for b in args.builds:
            if not (b / "build.json").exists():
                ap.error(f"{b} has no build.json")
        return stop_builds(args.builds, args.stop_repeat)
    if args.updater_arg is None:
        args.updater_arg = UPDATER_ARGS
    for t in (args.collector, args.log_collector, args.updater, args.private_key):
        if t and not Path(t).exists():
            ap.error(f"{t} not found (see --help)")
    args.updater, args.private_key = str(Path(args.updater).resolve()), str(Path(args.private_key).resolve())
    args.updater_dir = str(Path(args.updater).parent)
    check_updater(args.updater)
    args.pool = args.boards - args.exclude
    for b in args.builds:
        if not (b / "build.json").exists():
            ap.error(f"{b} has no build.json")
        info = json.loads((b / "build.json").read_text())
        if "federates" not in info:
            ap.error(f"{b} was configured but never built (build.json has no federates)")
        if any(f.get("memory", {}).get("fits") is False for f in info["federates"]):
            ap.error(f"{b} does not fit into memory (see memory in its build.json)")
        if missing := [i for i in zephyr_ids(info) if not (b / f"{i}.bin").exists()]:
            ap.error(f"{b} has no binaries for ids {fmt_ids(missing)}")

    if updaters := running_updaters():
        ap.error("linc-updater is still running (it holds TFTP port 69), stop it with "
                 "`sudo pkill -INT -x linc-updater`:\n  " + "\n  ".join(updaters))

    Path(args.logs).mkdir(parents=True, exist_ok=True)
    batch_log = Path(args.logs) / f"batch-{datetime.now():%Y%m%dT%H%M%S}.log"
    log(f"{len(args.builds)} build(s); summary in {batch_log}")
    for i, b in enumerate(args.builds):
        try:
            ok = run_one(args, b, batch_log)
        except KeyboardInterrupt:
            log(f"batch stopped; not run: {' '.join(str(x) for x in args.builds[i + 1:]) or '-'}")
            sys.exit(130)
        if not ok and not args.keep_going and i + 1 < len(args.builds):
            log(f"stopping the batch (boards missing); remaining: {' '.join(str(x) for x in args.builds[i + 1:])}")
            sys.exit(1)
    log("batch done")


if __name__ == "__main__":
    main()
