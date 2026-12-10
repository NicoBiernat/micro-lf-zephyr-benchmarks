#!/usr/bin/env python3
"""Configurations of a federated LF program for build_benchmark.sh (Python standard library only).

A configuration sets values that are fixed at compile time:
- parameters of the federated reactor, e.g. `federated reactor(n_receivers: int = 1, period: time = 100ms)`
- literals the compiler requires, e.g. `after 10ms` or `@maxwait(0)`. They are marked with a comment that names a
  key, e.g. `sender.out -> receivers.in after 10ms // config: after`. The marked line must contain exactly one
  number or time literal (outside of strings), which is replaced. Several lines can share a key (they must have the
  same value in the source), e.g. the `after` of a connection and a parameter that has to be equal to it.
- the network channel: `channel=coap` or `channel=tcp` replaces the interface annotations of all federates
  (`@interface_coap(name="coap0", address=...)` <-> `@interface_tcp(name="tcp0", address=...)`, the address stays).
  TCP also needs a Kconfig overlay (TCP, POSIX threads and sockets sized to the largest number of peers of a
  federate), see the command kconfig.
- addresses that follow a parameter: a line marked with `// address: <parameter>` gets the parameter's value as the
  last byte of its address string, e.g. `@interface_coap(name="coap0", address="192.168.1.14") // address:
  first_receiver_id`, so `first_receiver_id=13` sets the parameter and the address together.
- build options that are not in the source as a literal (recorded in build.json like the others):
  `logging=OFF|ERROR|WARN|INFO|LOG|DEBUG` replaces the `@logging("...")` of the federated reactor (default: its
  value), and build_benchmark.sh compiles the runtime with this level (LF_LOG_LEVEL_ALL; the template's CMake default
  would otherwise win in the shared build). OFF also silences the Zephyr federates completely: no network log, no
  UART log backend, printf compiled out (BENCHMARK_QUIET, see main.h), and the Kconfig overlay leaves out the log
  subsystem and the print-only diagnostics (see kconfig()). `clock_sync_period=<time>` (default 1s) sets the period of the clock-sync
  rounds of every federate: it adds `period = <ns>` to the instance's `@clock_sync(...)` or adds
  `@clock_sync(period = <ns>)` (only if it differs from 1 s, so the default build is the unchanged source).
  `coap_send_queue=<n>` (default 4) is the send queue of every CoAP channel (COAP_SEND_QUEUE_SIZE), e.g. 1 for
  FullyConnected with 80 or more workers, which does not fit into RAM otherwise. `coap_stats=true|false` (default
  false) compiles the per-channel diagnostics of the CoAP channel in or out (COAP_UDP_IP_CHANNEL_STATS, ≈ 136 B per
  channel); they are only printed to the log, the uploaded CoAP totals do not depend on them.
- placement of the federates on the boards: `placement=free|pinned`. The sources give every Zephyr federate the
  address of its controller, 192.168.1.<id>. `pinned` keeps it: the federate only runs on controller <id> (needed
  for lamps and windows, which depend on the controller). `free` moves the address to 192.168.2.<id> (same last
  byte): the federate can run on any board, and run_benchmarks.py places it on controller <id> if that one is
  available and on a spare board otherwise. Default: `pinned` if the program drives lamps (`lamps=true`, or it calls
  lamps_init and has no lamps parameter, e.g. RunningLight), else `free`. Either
  way the firmware gets its address from federate_address.c (see the command address); 192.168.2.x stays clear of
  the linc addresses 192.168.1.x of boards that are not part of the run.
- optional lines: a line marked with `// switch: <key>` is kept with `<key>=true` (default) and commented out with
  `<key>=false`, e.g. the clock-sync star of LatencyChain (`clock_sync_star=false` builds the plain chain).
- federates on a Linux host: `native_federates=<instance>[+<instance>...]` (default `none`) builds the listed
  instances for POSIX instead of Zephyr: it adds `@platform("NATIVE")` to the instantiation and gives its interface
  the host's address (NATIVE_HOST_IP). `+` separates several instances, because a comma means one build per value
  (`native_federates=none,sender` builds both variants). Only with `channel=tcp` (the only channel that runs on
  POSIX), not for banks, and for now only one instance: the metrics-collector identifies a federate by the last
  byte of its source address, so two federates on one host would get the same id.

Commands:
    expand <program> [--name NAME] [--experiment EXPERIMENT] [key=value[,value...] ...]
        Writes one directory builds/<name> per combination of the given values, with the configured source
        (<program>.ulf) and build.json (everything but the federates), and prints the directories. <name> is NAME
        (default: EXPERIMENT-program, or the program) followed by -key=value for every key given on the command
        line. EXPERIMENT (e.g. T1.1) is stored in build.json; the analysis groups the runs by it.
    finish <build directory> <src-gen directory of the program>
        Adds the federates (from the federate.json files generated by lfc) to build.json.
    address <src-gen directory of the program>
        Writes federate_address.c (the federate's LF address, see lf_federate_ipv4 in lf_main.c) next to the
        generated code of every Zephyr federate. Called by finish and by build.sh.
    kconfig <build directory> <output file>
        Writes the Kconfig overlay of the build's channel (empty for CoAP, whose settings are in prj.conf).
    memory <build directory> <id> <build seconds> <zephyr build directory> [<linker output>]
        Records the memory of federate <id> in build.json (federates[].memory): FLASH and RAM used, as the linker
        counts them (from the start of the region to the end of its last section), the region sizes and the build
        time. If the link failed because a region overflowed (the linker output names the region and the bytes),
        the federate is recorded with fits = false. For the federate with the most RAM of the configuration, the
        RAM symbols are written to ram_symbols.tsv (size, symbol, section).
"""

import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILDS = ROOT / "builds"

TIME_UNITS = r"(?:nsecs?|ns|usecs?|us|msecs?|ms|secs?|seconds?|s|mins?|minutes?|hours?|h|days?|d|weeks?)"
# A number with an optional time unit, or forever/never, that is not part of an identifier, a string or an address.
LITERAL = re.compile(rf"(?<![\w.\"])(?:\d+(?:\.\d+)?(?:\s*{TIME_UNITS})?|forever|never)(?![\w.\"])")
MARKER = re.compile(r"//.*\bconfig:\s*(\w+)")
SWITCH_MARKER = re.compile(r"//.*\bswitch:\s*(\w+)")
ADDRESS_MARKER = re.compile(r"//.*\baddress:\s*(\w+)")
ADDRESS = re.compile(r'(address\s*=\s*"\d+\.\d+\.\d+\.)(\d+)(")')
NATIVE_HOST_IP = "192.168.0.1"  # the Lighthouse VM, which also runs the metrics-collector
PINNED_NET = "192.168.1."  # the controllers' own (linc) addresses: a federate here only runs on that controller
FREE_NET = "192.168.2."  # LF addresses of federates that may run on any board (placement=free)
PLACEMENTS = ("free", "pinned")
HEADER = re.compile(r"\bfederated\s+reactor\s*(?:\w+\s*)?\(")
PARAM = re.compile(r"(\w+)\s*:\s*[\w\[\]* ]+?\s*=\s*([^,]+?)\s*(?=,|$)")


def fail(msg):
    sys.exit(f"benchmark_config: {msg}")


def header_span(source):
    """Start and end (exclusive) of the parameter list of the federated reactor."""
    m = HEADER.search(source)
    if not m:
        fail("no `federated reactor(...)` with parameters found")
    depth, i = 1, m.end()
    while depth:
        if i >= len(source):
            fail("unbalanced parentheses in the federated reactor header")
        depth += {"(": 1, ")": -1}.get(source[i], 0)
        i += 1
    return m.end(), i - 1


def parameters(source):
    """{name: (start, end) of the default value} of the federated reactor's parameters."""
    start, end = header_span(source)
    header = re.sub(r"//[^\n]*", lambda c: " " * len(c.group()), source[start:end])  # keep offsets
    return {m.group(1): (start + m.start(2), start + m.end(2)) for m in PARAM.finditer(header)}


def markers(source):
    """{key: [(start, end) of the literal]} of the marked lines."""
    found, offset = {}, 0
    for line in source.splitlines(keepends=True):
        m = MARKER.search(line)
        if m:
            code = line[:line.index("//")]
            code_no_strings = re.sub(r'"[^"]*"', lambda s: " " * len(s.group()), code)
            literals = list(LITERAL.finditer(code_no_strings))
            if len(literals) != 1:
                fail(f"line marked with `config: {m.group(1)}` must contain exactly one literal: {line.strip()}")
            found.setdefault(m.group(1), []).append((offset + literals[0].start(), offset + literals[0].end()))
        offset += len(line)
    return found


# Interface annotation of a federate (not in a comment): @interface_coap(name="coap0", ... or @interface_tcp(...
INTERFACE = re.compile(r'^(\s*)@interface_(coap|tcp)\(\s*name\s*=\s*"[^"]*"', re.MULTILINE)
CHANNELS = ("coap", "tcp")


def source_channel(source):
    channels = {m.group(2) for m in INTERFACE.finditer(source)}
    if len(channels) != 1:
        fail(f"expected interface annotations of one channel (@interface_coap or @interface_tcp), found {channels}")
    return channels.pop()


def address_markers(source):
    """[(line index, parameter)] of the lines marked with `address: <parameter>`."""
    found = []
    for i, line in enumerate(source.splitlines()):
        m = ADDRESS_MARKER.search(line)
        if m:
            if len(ADDRESS.findall(line[:line.index("//")])) != 1:
                fail(f"line marked with `address: {m.group(1)}` must contain exactly one IPv4 address: {line.strip()}")
            found.append((i, m.group(1)))
    return found


def substitute_addresses(source, values):
    """Sets the last byte of the address on every line marked with `address: <parameter>` to the parameter."""
    lines = source.splitlines(keepends=True)
    for i, param in address_markers(source):
        if param in values:
            byte = values[param]
            if not re.fullmatch(r"\d+", byte) or not 1 <= int(byte) <= 254:
                fail(f"{param}={byte} is used as the last byte of an address, so it must be in 1..254")
            code, comment = lines[i][:lines[i].index("//")], lines[i][lines[i].index("//"):]
            lines[i] = ADDRESS.sub(lambda m: m.group(1) + byte + m.group(3), code) + comment
    return "".join(lines)


def substitute_native(source, native, channel):
    """Builds the instances in `native` ('none' or 'a+b') for POSIX: @platform("NATIVE") and the host's address."""
    instances = [] if native == "none" else [x for x in native.split("+") if x]
    if not instances:
        return source
    if channel != "tcp":
        fail(f"native_federates needs channel=tcp (the only network channel on POSIX), not {channel}")
    if len(instances) > 1:
        fail("only one native federate is supported for now: federates on one host share its address, and the "
             "metrics-collector identifies a federate by the last byte of its source address")
    lines = source.splitlines(keepends=True)
    for inst in instances:
        pattern = re.compile(rf"^(\s*){re.escape(inst)}\s*=\s*new\s*(\[?)")
        hits = [(i, m) for i, line in enumerate(lines) if (m := pattern.match(line))]
        if len(hits) != 1:
            fail(f"native_federates: expected one instantiation `{inst} = new ...`, found {len(hits)}")
        i, m = hits[0]
        if m.group(2):
            fail(f"native_federates: {inst} is a bank; only single federates can be native")
        # The annotations of the instantiation are the lines directly above it that start with @ (or are comments).
        j = i - 1
        interface = None
        while j >= 0 and re.match(r"\s*(@|//)", lines[j]):
            if re.match(r"\s*@platform", lines[j]):
                fail(f"native_federates: {inst} already has a @platform annotation")
            if INTERFACE.match(lines[j]):
                interface = j
            j -= 1
        if interface is None:
            fail(f"native_federates: {inst} has no @interface_... annotation")
        ip_re = re.compile(r'(address\s*=\s*")[^"]*(")')
        if not ip_re.search(lines[interface]):
            fail(f"native_federates: the interface of {inst} has no address")
        lines[interface] = ip_re.sub(lambda a: a.group(1) + NATIVE_HOST_IP + a.group(2), lines[interface], count=1)
        lines.insert(i, f'{m.group(1)}@platform("NATIVE") // native_federates={native}\n')
    return "".join(lines)


LOGGING = re.compile(r'^(\s*@logging\(\s*")(\w+)("\s*\))', re.MULTILINE)
LOG_LEVELS = ("OFF", "ERROR", "WARN", "INFO", "LOG", "DEBUG")
CLOCK_SYNC = re.compile(r"^(\s*)@clock_sync\(([^)]*)\)")
DEFAULT_CLOCK_SYNC_PERIOD = "1s"
DEFAULT_COAP_SEND_QUEUE = "4"  # the template's CMakeLists.txt default
DEFAULT_COAP_STATS = "false"  # the template's CMakeLists.txt default (on in the builds before 2026-12-04)
NS = {"ns": 1, "us": 10**3, "ms": 10**6, "s": 10**9, "min": 60 * 10**9}


def time_ns(v):
    m = re.fullmatch(r"(\d+)\s*(ns|us|ms|s|min)", v.strip())
    if not m:
        fail(f"clock_sync_period must be a time like 2s or 500ms, not {v}")
    return int(m.group(1)) * NS[m.group(2)]


def source_logging(source):
    levels = [m.group(2) for m in LOGGING.finditer(source)]
    if len(levels) != 1:
        fail(f"expected one @logging(\"...\") annotation, found {len(levels)}")
    return levels[0].upper()


def substitute_logging(source, level):
    if level.upper() not in LOG_LEVELS:
        fail(f"logging must be one of {', '.join(LOG_LEVELS)}, not {level}")
    # lfc does not accept @logging("OFF"); the runtime's level comes from build_benchmark.sh (LF_LOG_LEVEL_OFF)
    annotation = "ERROR" if level.upper() == "OFF" else level.upper()
    return LOGGING.sub(lambda m: m.group(1) + annotation + m.group(3), source)


def substitute_clock_sync_period(source, period):
    """Sets the clock-sync period of every instantiation in the federated reactor (each is a federate)."""
    ns = time_ns(period)
    if ns == time_ns(DEFAULT_CLOCK_SYNC_PERIOD):
        return source
    _, end = header_span(source)
    body_start = source.index("{", end)
    depth, k = 1, body_start + 1
    while depth:
        depth += {"{": 1, "}": -1}.get(source[k], 0)
        k += 1
    first, last = source[:body_start].count("\n"), source[:k].count("\n")
    lines = source.splitlines(keepends=True)
    inst = re.compile(r"^(\s*)\w+\s*=\s*new\b")
    for i in range(last, first, -1):  # backwards, so inserted lines do not shift the ones still to visit
        m = inst.match(lines[i])
        if not m:
            continue
        j, found = i - 1, False
        while j > first and re.match(r"\s*(@|//)", lines[j]):
            c = CLOCK_SYNC.match(lines[j])
            if c:
                args = [a for a in (x.strip() for x in c.group(2).split(",")) if a and not a.startswith("period")]
                lines[j] = CLOCK_SYNC.sub(lambda _: f"{c.group(1)}@clock_sync({', '.join(args + [f'period = {ns}'])})",
                                          lines[j], count=1)
                found = True
            j -= 1
        if not found:
            lines.insert(i, f"{m.group(1)}@clock_sync(period = {ns}) // clock_sync_period={period}\n")
    return "".join(lines)


def switch_markers(source):
    """{key: [line index]} of the lines marked with `switch: <key>`."""
    found = {}
    for i, line in enumerate(source.splitlines()):
        m = SWITCH_MARKER.search(line)
        if m:
            found.setdefault(m.group(1), []).append(i)
    return found


def substitute_switches(source, values):
    """Comments out the lines of every switch whose value is false."""
    lines = source.splitlines(keepends=True)
    for key, indices in switch_markers(source).items():
        v = values.get(key, "true")
        if v not in ("true", "false"):
            fail(f"{key} is a switch: true or false, not {v}")
        if v == "false":
            for i in indices:
                lines[i] = re.sub(r"^(\s*)", lambda m: m.group(1) + f"// ({key}=false) ", lines[i], count=1)
    return "".join(lines)


def configurable(source):
    """{key: (default value, [(start, end)])} of all parameters, marked literals, the channel and the native
    federates."""
    keys = {name: (source[s:e], [(s, e)]) for name, (s, e) in parameters(source).items()}
    for _, param in address_markers(source):
        if param not in keys:
            fail(f"`address: {param}` does not name a parameter of the federated reactor")
    keys["channel"] = (source_channel(source), [])
    keys["native_federates"] = ("none", [])
    keys["logging"] = (source_logging(source), [])
    keys["clock_sync_period"] = (DEFAULT_CLOCK_SYNC_PERIOD, [])
    keys["coap_send_queue"] = (DEFAULT_COAP_SEND_QUEUE, [])
    keys["coap_stats"] = (DEFAULT_COAP_STATS, [])
    keys["placement"] = ("auto", [])  # resolved by default_placement
    for key in switch_markers(source):
        if key in keys:
            fail(f"`switch: {key}` has the name of another key")
        keys[key] = ("true", [])
    for key, spans in markers(source).items():
        values = {source[s:e] for s, e in spans}
        if len(values) != 1:
            fail(f"lines marked with `config: {key}` have different values in the source: {sorted(values)}")
        if key in keys:
            fail(f"`config: {key}` has the name of a parameter of the federated reactor")
        keys[key] = (values.pop(), spans)
    return keys


def default_placement(source, params):
    """pinned for programs that drive lamps (they depend on the controller): `lamps=true`, or a program that calls
    lamps_init without a lamps parameter (e.g. RunningLight); free otherwise."""
    if "lamps" in params:
        return "pinned" if str(params["lamps"]).strip() == "true" else "free"
    return "pinned" if "lamps_init" in source else "free"


def substitute_placement(source, placement):
    """placement=free: moves the interface addresses of the federates from 192.168.1.x to 192.168.2.x."""
    if placement not in PLACEMENTS:
        fail(f"placement must be one of {', '.join(PLACEMENTS)}, not {placement}")
    if placement == "pinned":
        return source
    lines = source.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if INTERFACE.match(line):
            lines[i] = line.replace(f'"{PINNED_NET}', f'"{FREE_NET}')
    return "".join(lines)


def substitute(source, keys, values):
    channel = values.get("channel", keys["channel"][0])
    if channel not in CHANNELS:
        fail(f"channel must be one of {', '.join(CHANNELS)}, not {channel}")
    # Literals and parameters first (by offset in the original source), then the line-based transformations.
    spans = sorted(((s, e, values[k]) for k, (_, ss) in keys.items() if k in values for s, e in ss), reverse=True)
    for s, e, v in spans:
        source = source[:s] + v + source[e:]
    source = substitute_addresses(source, values)
    source = substitute_switches(source, values)
    source = substitute_native(source, values.get("native_federates", "none"), channel)
    if "logging" in values:
        source = substitute_logging(source, values["logging"])
    if "clock_sync_period" in values:
        source = substitute_clock_sync_period(source, values["clock_sync_period"])
    if not re.fullmatch(r"[1-9]\d*", values.get("coap_send_queue", DEFAULT_COAP_SEND_QUEUE)):
        fail(f"coap_send_queue must be a positive integer, not {values['coap_send_queue']}")
    if values.get("coap_stats", DEFAULT_COAP_STATS) not in ("true", "false"):
        fail(f"coap_stats must be true or false, not {values['coap_stats']}")
    source = substitute_placement(source, values["placement"])
    if "channel" in values:
        source = INTERFACE.sub(lambda m: f'{m.group(1)}@interface_{channel}(name="{channel}0"', source)
    return source


def json_value(v):
    """LF value as JSON: integers and booleans as such, everything else (times, strings) as text."""
    v = v.strip()
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if v in ("true", "false"):
        return v == "true"
    return v.strip('"')


def git_version(path):
    try:
        head = subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(path), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True, check=True).stdout.strip()
        return head + ("+dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return None


def zephyr_version(path):
    """Revision of the Zephyr tree and a hash of its local changes (the patches in patches/ are applied to it, so it
    is dirty by design): tracked changes (git diff) plus the contents of the untracked files. Also the hash of every
    patch file, to see which patch versions the tree should contain."""
    try:
        run = lambda *a: subprocess.run(["git", "-C", str(path), *a], capture_output=True, check=True).stdout
        head = run("rev-parse", "--short", "HEAD").decode().strip()
        tag = subprocess.run(["git", "-C", str(path), "describe", "--tags", "--always"], capture_output=True,
                             text=True).stdout.strip()
        h = hashlib.sha256(run("diff", "HEAD"))
        for f in sorted(run("ls-files", "--others", "--exclude-standard").decode().split()):
            h.update(f.encode() + b"\0" + (path / f).read_bytes())
    except (OSError, subprocess.CalledProcessError):
        return {}
    patches = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()[:12] for p in sorted((ROOT / "patches").glob("*.patch"))}
    return {"zephyr": f"{tag} ({head})", "zephyr_changes": h.hexdigest()[:12], "zephyr_patches": patches}


def expand(args):
    program, name, experiment, assignments = None, None, None, []
    it = iter(args)
    for a in it:
        if a == "--name":
            name = next(it, None) or fail("--name needs a value")
        elif a == "--experiment":
            experiment = next(it, None) or fail("--experiment needs a value")
        elif "=" in a:
            assignments.append(a)
        elif program is None:
            program = a
        else:
            fail(f"unexpected argument {a}")
    if program is None:
        fail("no program given")
    if name is None and experiment:
        name = f"{experiment}-{program}"
    path = ROOT / "src" / f"{program}.ulf"
    if not path.exists():
        fail(f"{path} not found")
    source = path.read_text()
    keys = configurable(source)

    given = {}
    for a in assignments:
        k, _, v = a.partition("=")
        if k not in keys:
            fail(f"unknown key {k}; configurable: {', '.join(keys)}")
        given[k] = [x.strip() for x in v.split(",")]
        if k == "logging":
            given[k] = [x.upper() for x in given[k]]

    built = datetime.now().astimezone().isoformat(timespec="seconds")
    versions = {"lf-zephyr-uc-template": git_version(ROOT)}
    if os.environ.get("REACTOR_UC_PATH"):
        versions["reactor-uc"] = git_version(os.environ["REACTOR_UC_PATH"])
    versions.update(zephyr_version(ROOT / "deps" / "zephyr"))

    for combination in itertools.product(*given.values()):
        values = dict(zip(given, combination))
        params = {k: values.get(k, keys[k][0]) for k in parameters(source)}
        placement = values.get("placement", default_placement(source, params))
        run_name = "-".join([name or program, *(f"{k}={v.replace(' ', '')}" for k, v in values.items())])
        directory = BUILDS / run_name
        if directory.exists():
            shutil.rmtree(directory)  # never mix binaries of two builds
        directory.mkdir(parents=True)
        configured = substitute(source, keys, {**values, "placement": placement})
        (directory / f"{program}.ulf").write_text(configured)
        effective = {k: values.get(k, default) for k, (default, _) in keys.items()}
        effective["placement"] = placement
        info = {
            "name": run_name,
            "program": program,
            "built": built,
            "versions": versions,
            "params": {k: json_value(effective[k]) for k in parameters(source)},
            "config": {k: json_value(effective[k]) for k in keys if k not in parameters(source) and k != "channel"},
            # e.g. "sender" or "none"; the platform of every federate is added by finish
            "channel": effective["channel"],
            "given": list(values),
        }
        if experiment:
            info["experiment"] = experiment
        digest = hashlib.sha256(json.dumps(info, sort_keys=True).encode() + configured.encode()).digest()
        info["build_id"] = int.from_bytes(digest[:4], "little") or 1  # 0 means "unknown" on the device
        (directory / "build.json").write_text(json.dumps(info, indent=2) + "\n")
        print(directory.relative_to(ROOT))


def finish(args):
    if len(args) != 2:
        fail("usage: finish <build directory> <src-gen directory>")
    directory, src_gen = Path(args[0]), Path(args[1])
    info = json.loads((directory / "build.json").read_text())
    federates, channels, peers = [], set(), 0
    for f in sorted(src_gen.glob("*/federate.json")):
        fed = json.loads(f.read_text())
        ip = fed["default_interface"]["ip_address"]
        channels.add(fed["default_interface"]["type"])
        bank = fed.get("bank_idx") if fed.get("is_bank") else None
        platform = fed.get("platform", "auto").upper()  # lfc writes e.g. "native" (Linux host) or "auto"/"zephyr" (a board)
        if platform != "NATIVE":  # the Kconfig overlay is only for the Zephyr federates
            peers = max(peers, len(fed["default_interface"].get("endpoints", [])))  # one endpoint per peer channel
        federates.append({
            "id": int(ip.rsplit(".", 1)[1]),
            "ip": ip,
            # pinned: only runs on controller <id>; otherwise run_benchmarks.py chooses the board
            "pinned": platform != "NATIVE" and ip.startswith(PINNED_NET),
            "federate": fed["name"],  # e.g. receivers_3
            "instance": re.sub(r"_\d+$", "", fed["name"]) if bank is not None else fed["name"],
            "bank_index": bank,
            "grandmaster": fed.get("clock_sync_params", {}).get("grandmaster", False),
            "maxwait": fed.get("maxwait"),
            "platform": "native" if platform == "NATIVE" else "zephyr",
        })
    federates.sort(key=lambda f: f["id"])
    write_addresses(src_gen)
    ids = [f["id"] for f in federates]
    if len(set(ids)) != len(ids):
        fail(f"several federates have the same IP address: {ids}")
    channel = ",".join(sorted(c.split("_")[0].lower() for c in channels))  # COAP_UDP_IP -> coap, TCP_IP -> tcp
    if channel != info.get("channel", channel):
        fail(f"lfc generated {channel} channels, but the configuration has channel={info['channel']}")
    info["channel"] = channel
    info["max_peers"] = peers  # largest number of network channels of one Zephyr federate
    info["federates"] = federates
    (directory / "build.json").write_text(json.dumps(info, indent=2) + "\n")


def write_addresses(src_gen):
    """federate_address.c with the LF address of every Zephyr federate in src_gen (see lf_federate_ipv4)."""
    for f in sorted(Path(src_gen).glob("*/federate.json")):
        fed = json.loads(f.read_text())
        if fed.get("platform", "auto").upper() == "NATIVE":
            continue
        ip = fed["default_interface"]["ip_address"]
        octets = ip.split(".")
        if len(octets) != 4 or not all(o.isdigit() and int(o) <= 255 for o in octets) or octets[0] == "0":
            fail(f"{fed['name']}: not an IPv4 address: {ip}")
        (f.parent / "federate_address.c").write_text(
            f"// generated by scripts/benchmark_config.py: LF address of federate {fed['name']} (see lf_main.c)\n"
            "#include <stdint.h>\n"
            f"const uint8_t lf_federate_ipv4[4] = {{{', '.join(octets)}}};\n")


def address(args):
    if len(args) != 1:
        fail("usage: address <src-gen directory of the program>")
    write_addresses(args[0])


def kconfig(args):
    """Kconfig overlay of the configuration: logging=OFF leaves out the log subsystem and the print-only diagnostics. TCP: the channel is reactor-uc's POSIX TCP channel (one socket and one worker
    thread with a 2 KiB stack per peer; a server channel has a listening and an accepted socket), so the POSIX threads
    and the socket limits are sized to the largest number of peers P of a federate in this build. CoAP stays enabled
    (prj.conf sets its sizes; disabling it would make Kconfig abort on those assignments), it is just unused."""
    if len(args) != 2:
        fail("usage: kconfig <build directory> <output file>")
    info = json.loads((Path(args[0]) / "build.json").read_text())
    lines = [f"# generated by scripts/benchmark_config.py for {info['name']} (channel {info['channel']})"]
    if info.get("config", {}).get("logging") == "OFF":
        lines += [
            # logging=OFF: no output at all, so the log subsystem and the diagnostics that only print are left out
            # (≈ 15 KB of RAM: the 12 KB log buffer, the log thread and its stack, the net backend). The options
            # behind the uploaded runtime record (THREAD_RUNTIME_STATS, THREAD_MONITOR, THREAD_NAME,
            # THREAD_STACK_INFO, INIT_STACKS, NET_STATISTICS_USER_API) and the stack checks stay on.
            "CONFIG_LOG=n",
            # Without the log subsystem, printk would write to the UART synchronously (milliseconds per line).
            "CONFIG_PRINTK=n",
            "CONFIG_BOOT_BANNER=n",  # selects PRINTK
            "CONFIG_CONSOLE=n",
            "CONFIG_UART_CONSOLE=n",
            "CONFIG_STDOUT_CONSOLE=n",
            # Printed after the run only (stack usage, coredump over the log, pool maxima of print_net_diagnostics)
            "CONFIG_THREAD_ANALYZER=n",
            "CONFIG_DEBUG_COREDUMP=n",
            "CONFIG_NET_BUF_POOL_USAGE=n",
            "CONFIG_MEM_SLAB_TRACE_MAX_UTILIZATION=n",
        ]
    if info["channel"] == "tcp":
        p = info["max_peers"]
        lines += [
            f"# at most {p} peers per federate",
            "CONFIG_NET_TCP=y",
            "CONFIG_POSIX_API=y",
            "CONFIG_POSIX_THREADS=y",
            f"CONFIG_POSIX_THREAD_THREADS_MAX={p + 2}",
            f"CONFIG_MAX_PTHREAD_MUTEX_COUNT={p + 4}",
            f"CONFIG_MAX_PTHREAD_COND_COUNT={p + 4}",
            # listening + accepted socket per channel, upload, remote stop listener (lf_main.c), spare
            f"CONFIG_NET_MAX_CONTEXTS={2 * p + 5}",
            f"CONFIG_NET_MAX_CONN={2 * p + 7}",
            # File descriptors: a server channel holds 4 (listening socket, accepted socket, both ends of its
            # "send_failed" socketpair), a client channel 3. Plus stdin/stdout/stderr (POSIX_DEVICE_IO), 2 eventfds,
            # the CoAP server socket, the sockets service, the upload socket and spare. With 2 per channel, the
            # sender of an 8-receiver star ran out of fds (accept() failed with ENFILE) and reset.
            f"CONFIG_ZVFS_OPEN_MAX={4 * p + 10}",
            # One socketpair per channel, statically allocated (148 B per end). The default (NET_SOCKETPAIR_HEAP)
            # takes them from the system heap, which only has room for about two (868 B), so a federate with more
            # than 2 TCP channels failed to create them.
            "CONFIG_NET_SOCKETPAIR_STATIC=y",
            f"CONFIG_NET_SOCKETPAIR_MAX={p + 2}",
            # Zephyr keeps a connection's unacked data in TX buffers (send window MAX(TX_COUNT*DATA_SIZE/3,
            # NET_IPV6_MTU) = 1280 B = 10 of prj.conf's 16 buffers) and copies every segment (up to 536 B with the
            # IPv4 MTU of 576) into new TX buffers. With 16 buffers (and the log backend's UDP packets) the copy never
            # gets buffers, so the measurement upload stalls after one window. 32 buffers: window 1365 B (11 buffers)
            # plus a full segment (5 + header) and room for the log backend and the federate channels.
            "CONFIG_NET_BUF_TX_COUNT=32",
            "CONFIG_NET_PKT_TX_COUNT=16",
        ]
    Path(args[1]).write_text("\n".join(lines) + "\n")


MEMORY_USAGE = re.compile(r"^\s*(\w+):\s+(\d+)\s+(B|KB|MB|GB)\s+(\d+)\s+(B|KB|MB|GB)\s+[\d.]+%", re.M)
OVERFLOW = re.compile(r"region `(\w+)' overflowed by (\d+) bytes")
UNIT = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3}


def _cmake_cache(build_dir, key):
    m = re.search(rf"^{key}:\w+=(.*)$", (build_dir / "CMakeCache.txt").read_text(), re.M)
    return m.group(1) if m else None


def _linker_expr(expr):
    """Value of a linker-script constant like (0x10000000 + 0x110000) or (264 * 1K)."""
    expr = re.sub(r"(\d+)\s*([KM])\b", lambda m: f"({m.group(1)}*{1024 if m.group(2) == 'K' else 1024**2})", expr)
    if not re.fullmatch(r"[\s\w()+\-*]+", expr) or re.search(r"[g-wyzG-WYZ_]", expr):
        fail(f"cannot evaluate the linker expression {expr}")
    return int(eval(expr, {"__builtins__": {}}))  # only numbers and + - * ( ), checked above


def _regions(build_dir):
    """{region: (origin, length)} from the MEMORY block of the Zephyr build's linker script
    (e.g. `RAM (wx) : ORIGIN = 0x20000000, LENGTH = (264 * 1K)`)."""
    script = build_dir / "zephyr" / "linker.cmd"
    if not script.exists():
        scripts = sorted((build_dir / "zephyr").glob("linker*.cmd"))
        if not scripts:
            return {}
        script = scripts[0]
    block = re.search(r"MEMORY\s*\{(.*?)\}", script.read_text(), re.S)
    regions = {}
    for m in re.finditer(r"^\s*(\w+)\s*\([^)]*\)\s*:\s*ORIGIN\s*=\s*(.+?),\s*LENGTH\s*=\s*(.+?)\s*$",
                         block.group(1) if block else "", re.M):
        regions[m.group(1)] = (_linker_expr(m.group(2)), _linker_expr(m.group(3)))
    return regions


def _sections(objdump, elf):
    """[(name, size, vma, lma, alloc)] of the ELF's sections."""
    out = subprocess.run([objdump, "-h", str(elf)], capture_output=True, text=True, check=True).stdout
    sections = []
    lines = out.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"\s*\d+\s+(\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)", line)
        if m:
            flags = lines[i + 1] if i + 1 < len(lines) else ""
            sections.append((m.group(1), int(m.group(2), 16), int(m.group(3), 16), int(m.group(4), 16),
                             "ALLOC" in flags))
    return sections


def memory(args):
    if len(args) not in (4, 5):
        fail("usage: memory <build directory> <id> <build seconds> <zephyr build directory> [<linker output>]")
    directory, fid, seconds, build_dir = Path(args[0]), int(args[1]), float(args[2]), Path(args[3])
    log = Path(args[4]).read_text(errors="replace") if len(args) == 5 else ""
    info = json.loads((directory / "build.json").read_text())
    fed = next((f for f in info["federates"] if f["id"] == fid), None) or fail(f"no federate with id {fid}")
    regions = _regions(build_dir)
    mem = {"build_s": round(seconds, 1)}
    for name in ("FLASH", "RAM"):
        if name in regions:
            mem[f"{name.lower()}_size"] = regions[name][1]
    overflows = OVERFLOW.findall(log)
    elf = build_dir / "zephyr" / "zephyr.elf"
    if overflows:
        mem["fits"] = False
        for region, n in overflows:  # the last report per region counts (the linker may report it twice)
            mem[f"{region.lower()}_overflow"] = int(n)
            if f"{region.lower()}_size" in mem:
                mem[region.lower()] = mem[f"{region.lower()}_size"] + int(n)
    else:
        mem["fits"] = True
        # Zephyr's own numbers (the linker's --print-memory-usage, "RAM: 123456 B 264 KB 46.7%"), else the same
        # computed from the section headers: from the region's origin to the end of its last section.
        usage = {m.group(1): int(m.group(2)) * UNIT[m.group(3)] for m in MEMORY_USAGE.finditer(log)}
        sections = _sections(_cmake_cache(build_dir, "CMAKE_OBJDUMP") or "objdump", elf) if elf.exists() else []
        for name, (origin, length) in regions.items():
            if name not in ("FLASH", "RAM"):
                continue
            if name in usage:
                mem[name.lower()] = usage[name]
                continue
            key = 3 if name == "FLASH" else 2  # FLASH: load address (code and the initial values of data)
            ends = [s[key] + s[1] for s in sections if s[4] and s[1] and origin <= s[key] < origin + length]
            if ends:
                mem[name.lower()] = max(ends) - origin
        best = max((f.get("memory", {}).get("ram", 0) for f in info["federates"] if f is not fed), default=0)
        if mem.get("ram", 0) >= best and elf.exists() and "RAM" in regions:
            _ram_symbols(build_dir, elf, regions["RAM"], directory / "ram_symbols.tsv", fid)
    fed["memory"] = mem
    (directory / "build.json").write_text(json.dumps(info, indent=2) + "\n")
    used = ", ".join(f"{k.upper()} {mem[k]} of {mem[k + '_size']} B" for k in ("flash", "ram")
                     if k in mem and f"{k}_size" in mem)
    print(f"Memory of {fid}: {used}" + ("" if mem["fits"] else " -- does not fit"))


def _ram_symbols(build_dir, elf, region, out, fid):
    """Every symbol with a size in the RAM region: size, name and the section it is in."""
    nm = _cmake_cache(build_dir, "CMAKE_NM") or "nm"
    origin, length = region
    sections = [s for s in _sections(_cmake_cache(build_dir, "CMAKE_OBJDUMP") or "objdump", elf)
                if s[4] and s[1] and origin <= s[2] < origin + length]
    rows = []
    for line in subprocess.run([nm, "-S", "--size-sort", str(elf)], capture_output=True, text=True,
                               check=True).stdout.splitlines():
        parts = line.split()
        if len(parts) != 4:
            continue
        addr, size, name = int(parts[0], 16), int(parts[1], 16), parts[3]
        section = next((s[0] for s in sections if s[2] <= addr < s[2] + s[1]), None)
        if section is not None:
            rows.append((size, name, section))
    rows.sort(reverse=True)
    out.write_text(f"# RAM symbols of federate {fid}\nsize\tsymbol\tsection\n"
                   + "".join(f"{size}\t{name}\t{section}\n" for size, name, section in rows))


if __name__ == "__main__":
    commands = {"expand": expand, "finish": finish, "address": address, "kconfig": kconfig, "memory": memory}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        fail(__doc__)
    commands[sys.argv[1]](sys.argv[2:])
