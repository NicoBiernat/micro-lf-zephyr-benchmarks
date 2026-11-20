"""Analysis of the micro-LF benchmark results collected by the metrics-collector.

Modules:
    benchmarks  which benchmarks exist and what the analysis needs to know about them
    results     loading the collector files of one run into a Run
    clocksync   quantities derived from the clock-sync records
    metrics     statistics of a run (per federate, per tag, summary)
    plots       figures of one run (plots.run) and across runs (plots.sweeps)
"""
