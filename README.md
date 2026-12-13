# micro-LF Zephyr Template

![Header](https://micro-lf.org/assets/header/zephyr.svg)

- **Git:** <https://github.com/zephyrproject-rtos/zephyr/>
- **Supported Boards:** <https://docs.zephyrproject.org/4.1.0/boards/index.html>
- **Documentation:** <https://docs.zephyrproject.org/4.1.0/>
- **micro-LF Docs:** <https://micro-lf.org>

______

This is a west-centric project template for micro-LF applications targeting the Zephyr RTOS.

## 1. Prerequisites

### 1.1. Basic

You must use one of the following operating systems:

- `Linux` Officially supported are Debian & Ubuntu
- `macOS`

Your system must have the following software packages (you likely have at least some of these already):

- `git` — [a distributed version control system](https://git-scm.com/)
- `java` — [Java 17](https://openjdk.org/projects/jdk/17)

### 1.2. micro-LF

This template is for running micro-LF applications on the Zephyr RTOS. It uses [reactor-uc](https://github.com/lf-lang/reactor-uc), the runtime that facilitates the execution. Clone this repo with one of the following commands:

#### Clone via HTTPS

```bash
git clone https://github.com/lf-lang/reactor-uc.git --recurse-submodules
```

#### Or Clone via SSH

```bash
git clone git@github.com:lf-lang/reactor-uc.git --recurse-submodules
```

And make sure that the `REACTOR_UC_PATH` environment variable is pointing to it.

### Getting started

Press `Use template` in the upper right corner and choose `Create a new repository`. Then clone this new repository to your machine.
To start developing in your new repo, you must first install the Zephyr dependencies, toolchains and SDK.
This requires you to follow selected parts of the Zephyr official Getting Started guide.

1. Install the dependencies used by Zephyr by following the steps in [Install Dependencies](https://docs.zephyrproject.org/4.1.0/develop/getting_started/index.html#install-dependencies)

2. Then install the Zephyr toolchains and SDK by following the steps in [Install the Zephyr SDK](https://docs.zephyrproject.org/4.1.0/develop/getting_started/index.html#install-the-zephyr-sdk)

Within your newly cloned project, create and activate a virtual environment for this project.

```sh
python3 -m venv ./venv
source ./venv/bin/activate
```

**IMPORTANT**: Remember to always activate the virtual environment before using the template.

Install the west, the Zephyr build tool

```sh
pip install west
```

Pull down the Zephyr RTOS sources using west (this can take a while)

```sh
west update
```

Install Python dependencies

```sh
pip install -r deps/zephyr/scripts/requirements.txt
```

Export a CMake package

```sh
west zephyr-export
```

## HelloWorld

To build and emulate the provided [HelloWorld.ulf](./src/HelloWorld.ulf) using the `native_posix` target, do:

```sh
west build -t run
```

## Changing the target board

To build for a different board, e.g. the `qemu_cortex_m3` emulation. Either change the `BOARD` variable in [CMakeLists.txt](./CMakeLists.txt), or using `west`:

```sh
west build -b qemu_cortex_m3 -p always -t run
```

Note the `-p always` which is a `west` option for cleaning the build directory. This must be used when changing the target board. Alternatively `west clean` can be run in between.

## Changing the micro-LF application

The `LF_MAIN` CMake variable decides which micro-LF application to build. This can either be modified in [CMakeLists.txt](/CMakeLists.txt) or from the command line. To build [Blinky.ulf](/src/Blinky.ulf) for Adafruit Feather do:

```sh
west build -b adafruit_feather -p always -- -DLF_MAIN=Blinky
```

With `west`, CMake arguments are separated from `west` arguments with a `--`.

## Building configurations of a federated benchmark

`build_benchmark.sh` builds one or more configurations of a federated program, each into its own directory
`builds/<name>` with one firmware per federate (`<id>.bin`, id = last byte of the federate's LF address), the configured
source and a `build.json` (program, parameters, versions, build id and the federates with id, IP, instance and bank
index).

A configuration sets parameters of the `federated reactor` and literals that must be literals for the compiler (e.g.
`after 10ms` or `@maxwait(0)`), which are marked with a comment naming a key:

```lf
sender.out -> receivers.in after 10ms // config: after
```

Several values per key build every combination:

```sh
./build_benchmark.sh Star n_receivers=1,15,118 after=0,10ms
```

`channel=coap` or `channel=tcp` selects the network channel: it replaces the `@interface_coap`/`@interface_tcp`
annotations of all federates (the addresses stay) and, for TCP, adds a Kconfig overlay with TCP, POSIX threads and
socket limits sized to the largest number of peers of a federate in the build.

### Placement: LF addresses and boards

A board has two addresses: its controller id from linc-boot (linc address `192.168.1.<id>`, MAC, `node_id()`, lamps)
and the LF address of the federate it runs, which the firmware takes from the generated `federate_address.c`
(`lf_federate_ipv4`, see `src/lf_main.c`). The sources give every federate the address of its controller,
`192.168.1.<id>`. The build key `placement` decides what happens with it:
- `placement=free` (default without lamps): the addresses move to `192.168.2.<id>` (same last byte). The federate can
  run on any board; `run_benchmarks.py` puts it on controller `<id>` if that board is available, else on a spare.
- `placement=pinned` (default for programs that drive lamps: `lamps=true`, or `lamps_init` without a `lamps`
  parameter, e.g. RunningLight; and every program built with `build.sh`): the address stays
  `192.168.1.<id>`, and the firmware only starts on controller `<id>` (on any other board it reboots into linc).

With `linc-updater -multi-binary` by hand, the binaries are flashed by name, i.e. federate `<id>` on controller `<id>`,
and only the controllers that have a `<id>.bin` in the directory get the update (linc-updater since 2026-12-10).

Every binary uploads the build id of its configuration with its measurements, so the metrics-collector only accepts
results of firmware from the build directory it was started on:

```sh
linc-updater -multi-binary -firmware-path builds/Star-n_receivers=118-after=10ms
metrics-collector -build builds/Star-n_receivers=118-after=10ms -results results
```

The collector writes the results to `<results>/<name>` (`-results`, default `results` relative to the working
directory).

### Measurement upload

After the run, every federate uploads its results as one protobuf message, `lfbench.Upload` in
[proto/benchmark.proto](proto/benchmark.proto): the measurements, tardy inputs, clock-sync rounds and the startup,
shutdown and runtime records. The firmware encodes it with the nanopb of reactor-uc (`src/benchmark.c`) straight
from its arrays, without a copy in RAM; the metrics-collector decodes it with `google.golang.org/protobuf`
(`metrics-collector/internal/upload`).

Tardy inputs are recorded twice: `new_tardy()` counts every one (`<id>-tardy.csv`, with the tardiness of the first
`N_TARDY` = 64), and `new_measurement(..., tardy)` flags the measurement whose input was late (column `tardy` of
`<id>.csv`, firmware since 2026-12-10). The analysis counts the flags in the same window as the latencies (after the
warm-up, before the cool-down) as `tardy_steady` and `tardy_fraction`; for older runs it falls back to the count over
the whole run (`tardy_window` in summary.csv says which).

The transports only carry the bytes:
- CoAP (default, `CONFIG_NET_TCP=n`): `POST /upload` to port 5690 (until 2026-12-12: 5683, the LF CoAP channel's port; the collector still listens there unless a native federate uses CoAP), in Block1 blocks of 512 bytes (RFC 7959).
- TCP (`CONFIG_NET_TCP=y`, and the native federates): `<length: varint> <message>` to port 1235.

The collector answers whether it saved the upload (CoAP: 2.04 / 4.03 / 4.00, TCP: one status byte); the firmware
tries up to three times, and the collector saves a repeated upload only once. Firmware of builds before 2026-12-08
(binary upload) needs the metrics-collector of that time. After a change of `proto/benchmark.proto`, regenerate the
code of both sides with `scripts/gen_proto.sh` (the generated files are committed).

To run several builds one after the other, use `scripts/run_benchmarks.py` on the server. Per build, it:
- places the federates on the boards that run linc (pinned ones on their controller, free ones on their preferred
  controller or a spare from the pool `--boards 13-131` without `--exclude 14-16`, the DLAN boards) and writes
  `placement.json` to the run's logs and results (the analysis adds the board as `controller` to `federates.csv`);
- starts the collectors and the native federates;
- updates all boards of the run with one `linc-updater` at the same time (it updates exactly the controllers that have
  a `<id>.bin` in its firmware directory; linc-updater since 2026-12-10, older ones are refused), and retries failed
  boards;
- waits for all uploads and for every board to be back in linc;
- stops everything again.

```sh
./run_benchmarks.py builds/T1.3-Star-*   # metrics-collector, log-collector, linc-updater and the key next to it; see --help
./run_benchmarks.py --exclude 14-16,101 builds/...   # never use board .101 (a dead board is replaced anyway)
./run_benchmarks.py --stop builds/<name>   # stop a federation of this build that is still running (repeated for 30 s)
```

Remote stop: every federate reactor has a physical action `remote_stop` (see `src/remote_stop.h`).
Ctrl-C in `run_benchmarks.py` (or `--stop`) sends a UDP packet to port 7777 of every board and SIGINT to the native
federates. A running federate then requests the shutdown of the federation, so the measurements up to then are
still uploaded; a board that has not started yet reboots into linc right away, and a board whose shutdown does not
finish within 15 s reboots, too. Boards that are still being updated do not get the stop: send it again once they
run (or cancel their update). New programs need the action, its registration in the startup reaction and
`reaction(remote_stop)` in every federate reactor (the snippet is in `src/remote_stop.h`).

Build options that are not literals in the source:
- `logging=WARN` sets the LF log level (it replaces `@logging`). `logging=OFF` also silences the boards completely:
  no network or UART log, `printf` compiled out, and (since 2026-12-10) the log subsystem, `printk`/console, thread
  analyzer, coredump and the pool-usage tracking left out of the firmware (≈ 15 KB less RAM per federate; the
  uploaded runtime record is unchanged).
- `clock_sync_period=2s` sets the clock-sync period of every federate.
- `coap_send_queue=1` sets the CoAP send queue (default 4).
- `coap_stats=true` compiles in the per-channel CoAP diagnostics (≈ 130 B RAM per channel, default off; on in the
  builds before 2026-12-04). They are only printed to the log (`logging=INFO`); the CoAP totals of the uploaded
  runtime record do not depend on them.
- `clock_sync_star=false` (LatencyChain) removes the clock-sync star: the plain chain. Generally, a line marked
  `// switch: <key>` is commented out with `<key>=false`.

All of them are recorded in `build.json`, together with the versions of the template, reactor-uc and the patched
Zephyr tree.

`build.json` also records the memory of every federate (`federates[].memory`: FLASH and RAM used as the linker counts
them, the region sizes, the build time) and `ram_symbols.tsv` the RAM symbols of the federate with the most RAM. A
configuration that does not fit into RAM is not an error: its first federate that overflows is recorded with
`fits: false` and the bytes of the overflow, the configuration gets no binaries (`run_benchmarks.py` refuses it), and
the script continues with the next one. `analysis/analyze.py --builds builds/...` turns this into the static
measurements (T1.5): RAM vs. peers with a linear fit (RAM per peer, the largest number of peers that fits), the RAM
by purpose, and the build time.

`-e EXPERIMENT` tags the builds with an experiment of the run plan (stored in `build.json`, name prefix), e.g.
`./build_benchmark.sh -e T1.3 Star n_receivers=1,15,118 after=0` builds `builds/T1.3-Star-n_receivers=1-after=0`, ...
The analysis (`analysis/analyze.py`) groups the runs by it: `report.md` has one section per experiment with the
runs, their key numbers and checks, findings, figures and the build commands of the experiments that depend on it;
`checks.md` says per run whether its results are complete and usable. A repetition is another run of the same build.

### Lighthouse: frames from outside (frame pipe)

`src/Lighthouse.ulf` with `animation=5` shows frames from outside of the federation (e.g. a model of the Lighthouse
backend) instead of its built-in animations. Only a sender on the Linux host reads them (`native_federates=sender`):

```sh
./build_benchmark.sh -e demo Lighthouse native_federates=sender channel=coap first_receiver_id=13 n_receivers=119 period=33ms after=30ms animation=5 timeout=600s logging=OFF
```

The sender opens the named pipe `/tmp/lighthouse-frames` (another path: environment variable `LH_FRAME_PIPE`, e.g.
`LH_FRAME_PIPE=/run/lh.fifo scripts/run_benchmarks.py ...`; the native federates inherit the environment) and creates
it if it does not exist. A bridge writes the frames into it:

- **Format:** 14 × 28 pixels of 3 bytes (R, G, B), row by row from the top row (14th floor), each row left to right:
  1176 bytes per frame, no header. Write every frame with one `write()` (atomic in a pipe), e.g.
  `bridge > /tmp/lighthouse-frames`.
- **Rate:** any. The sender keeps only the latest frame and sends it at every frame tag (`period`), so the facade
  always runs at the sender's frame rate and the bridge never delays the federation.
- **Start and stop:** the bridge can start before or after the run and can be restarted during it. The facade is black
  until the first frame and keeps the last frame while no bridge writes.

`scripts/lighthouse_test_frames.py rows|columns|ids` writes test patterns into the pipe (row order, column order, one
color per window), e.g. to check the setup without the backend. The reader is in `src/frame_pipe_posix.c`
(`src/frame_pipe.h`).

## Log level

The log level of the micro-LF app can be changed by setting the variable `LOG_LEVEL` in [CMakeLists.txt](./CMakeLists.txt) or by modifying it on the command line:

```sh
west build -t run -p always -- -DLOG_LEVEL=LF_LOG_LEVEL_DEBUG
```

## Cleaning all build artifacts

By passing `-p always` to `west`, the `build` folder is cleaned and the project is reconfigured by CMake. However, this does not clean the files generated by `ulfc`. For this we provide a custom west command `west clean` defined in [clean.py](./scripts/clean.py) which also cleans the files generated by `ulfc`. Use it to do a complete reset.

```sh
west clean
```

## Flashing to a board

To flash an application onto a board, simply use `west flash`. This may require the installation of additional, vendor-specific tools. See the [official docs](https://docs.zephyrproject.org/3.7.0/develop/west/build-flash-debug.html#west-flashing) for more information.

## West-centric development

This template integrates the micro-LF compiler `ulfc` into a `west`-based project. This requires that the user understands how to use `west` and Zephyr. Please refer to the [official docs](https://docs.zephyrproject.org/3.7.0/index.html) for more information.

## Troubleshooting

```sh
Command 'west' not found, did you mean:
```

or

```sh
Traceback (most recent call last):
  File "/home/erling/dev/lf-west-template/deps/zephyr/scripts/build/gen_kobject_list.py", line 62, in <module>
    import elftools
ModuleNotFoundError: No module named 'elftools'
```

Activate the virtual environment where the Zephyr dependencies are installed.
