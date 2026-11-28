# Ping test of the Lighthouse network

`ping_analysis.py` pings every controller (192.168.1.1 – .141 by default, i.e. all controller addresses of the
Lighthouse) and plots the results per controller and over all controllers, with warnings for outliers. Two protocols,
run separately because they test different layers of a controller:

- **`icmp`**: ICMP echo (system `ping`), answered by the W5500 in hardware.
- **`udp`**: application-level ping of linc (port 80), answered by linc in software (incl. pinging its lamps).

Defaults for both: one request every 5 ms until 1000 replies arrived, at most 5 s per controller.

Requirements: Python 3.10+ and `ping` from iputils (Linux).

## Setup

```bash
cd ping
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Usage

```bash
.venv/bin/python ping_analysis.py icmp    # ICMP ping of all controllers, then the analysis
.venv/bin/python ping_analysis.py udp     # linc UDP ping of all controllers, then the analysis
```

Every controller is probed first (3 replies within 1 s); one without a reply is recorded as unreachable and skipped,
so unused addresses cost 1 s instead of the full deadline (`--no-probe` tests every address fully).

Results go to `ping-results/<date>_<time>/`: one CSV named after the settings (e.g. `icmp_c1000_w5_i5ms.csv`) and the
figures `<name>-per-id.svg` and `<name>-global.svg` and `<name>-outliers.csv`. Warnings are printed for unreachable
controllers, duplicates, errors, and values above the thresholds. The default thresholds depend on the protocol,
because linc answers UDP in software (options `--loss`, `--max-rtt`, `--avg-rtt` override them):

| | packet loss | max RTT | avg + mdev RTT |
|---|---|---|---|
| `icmp` | > 1 % | > 15 ms | > 1 ms |
| `udp` | > 2 % | > 20 ms | > 4 ms |

Common options (the same for `icmp` and `udp`):

```bash
.venv/bin/python ping_analysis.py icmp 40 60             # only IDs 40..60
.venv/bin/python ping_analysis.py icmp -c 10000 -w 25    # longer test: 10000 replies, at most 25 s per controller
.venv/bin/python ping_analysis.py udp -i 0.01 -c 200     # one request every 10 ms, 200 replies
.venv/bin/python ping_analysis.py icmp -j 8              # 8 controllers in parallel (see below)
.venv/bin/python ping_analysis.py icmp -f png            # figures as PNG instead of SVG
.venv/bin/python ping_analysis.py analyze ping-results/<run>/*.csv   # analyze earlier results again
```

**Parallel tests (`-j N`)**: by default one controller is tested at a time, so every controller is measured without
other test traffic. With `-j N`, N controllers are tested at the same time: much faster, but the traffic adds up on
shared links (switch uplinks, DLAN) and on the measuring PC, which can raise RTT and loss. Use it for a quick overview
and `-j 1` to diagnose individual controllers. The CSV name ends in `_j<N>` for parallel runs.

See `.venv/bin/python ping_analysis.py icmp -h` (or `udp -h`) for the thresholds and all options.
