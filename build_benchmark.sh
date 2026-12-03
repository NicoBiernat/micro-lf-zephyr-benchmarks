#!/usr/bin/env bash
# Builds one or more configurations of a federated benchmark, each into its own directory builds/<name>:
#   <id>.bin       firmware per federate (id = last byte of its IP), as served by `linc-updater -multi-binary`
#   <Program>.ulf  the configured source that was compiled
#   prj.conf, channel.conf, zephyr.config
#                  Kconfig of the Zephyr firmware: the project file, the channel overlay and the merged .config
#   build.json     program, parameters, configured literals, versions, build id and the federates (id, IP,
#                  instance, bank index, grandmaster, memory: FLASH/RAM used and the build time), read by the
#                  metrics-collector (-build) and the analysis
#   ram_symbols.tsv  RAM symbols of the federate with the most RAM (static memory analysis, T1.5)
# A configuration that does not fit into a memory region is recorded in build.json (memory.fits = false, the bytes of
# the overflow) without binaries, and the script continues with the next configuration.
#
# A configuration sets parameters of the federated reactor and literals marked with `// config: <key>` (see
# scripts/benchmark_config.py). Several values per key build every combination:
#   ./build_benchmark.sh Star n_receivers=1,15,118 after=0,10ms
#   -> builds/Star-n_receivers=1-after=0, builds/Star-n_receivers=1-after=10ms, ...
# channel=coap or channel=tcp selects the network channel (interface annotations and Kconfig overlay).
# Every binary contains the build id of its configuration and uploads it with the measurements, so the
# metrics-collector rejects results of firmware from another build.
#
# All configurations of a program share one Zephyr build directory (build/<Program>-benchmark): the kernel and the
# runtime are compiled once, then only the generated code of each federate.

source .venv/bin/activate

function show_usage_and_exit {
    echo "Usage: ./build_benchmark.sh [-c] [-e EXPERIMENT] [-n NAME] Program [key=value[,value...] ...]"
    echo "-c: clean build (removes the Zephyr build directory of the program first)"
    echo "-e: experiment of the run plan (e.g. T1.1), stored in build.json; the analysis groups the runs by it"
    echo "-n: name of the build directories (default: EXPERIMENT-Program or Program), followed by -key=value for"
    echo "    every given key"
    echo "Example: ./build_benchmark.sh -e T1.3 Star n_receivers=1,15,118 after=0"
    echo "Sender on the Linux host: ./build_benchmark.sh Star native_federates=sender channel=tcp first_receiver_id=13"
    exit 1
}

CLEAN="false"
NAME_ARGS=()
while getopts "ce:n:" opt; do
    case $opt in
        c) CLEAN="true" ;;
        e) NAME_ARGS+=(--experiment "$OPTARG") ;;
        n) NAME_ARGS+=(--name "$OPTARG") ;;
        *) show_usage_and_exit ;;
    esac
done
shift $((OPTIND - 1))
[[ $# -ge 1 ]] || show_usage_and_exit
LF_MAIN=$1
shift

if ! grep -q "^\s*federated reactor" src/$LF_MAIN.ulf 2>/dev/null; then
    echo "src/$LF_MAIN.ulf not found or not federated (use build.sh for non-federated programs)"
    exit 1
fi

set -e

if [[ -z "${REACTOR_UC_PATH}" ]]; then
    echo "REACTOR_UC_PATH environment variable not set! Defaulting to \"/home/nico/git/master-thesis/reactor-uc\""
    export REACTOR_UC_PATH="/home/nico/git/master-thesis/reactor-uc"
fi

BUILD_DIR=build/${LF_MAIN}-benchmark
FED_SRC_DIR=$BUILD_DIR/federate_src
if [[ $CLEAN = "true" ]]; then
    echo "Removing $BUILD_DIR for a clean build"
    rm -rf $BUILD_DIR
fi

# Fails (and stops the script) on unknown keys or ambiguous markers before anything is built.
CONFIG_DIRS=$(python3 scripts/benchmark_config.py expand $LF_MAIN "${NAME_ARGS[@]}" "$@")
echo "Configurations:"
echo "$CONFIG_DIRS"

for DIR in $CONFIG_DIRS; do
    echo "=== $DIR ==="
    BUILD_ID=$(jq -r .build_id $DIR/build.json)
    # Build options of the configuration (see scripts/benchmark_config.py). Passed on every configure: the shared build
    # directory's CMake cache would otherwise keep the value of the previous configuration.
    LOG_LEVEL=LF_LOG_LEVEL_$(jq -r .config.logging $DIR/build.json)
    COAP_SEND_QUEUE_SIZE=$(jq -r .config.coap_send_queue $DIR/build.json)
    COAP_STATS=$([[ $(jq -r .config.coap_stats $DIR/build.json) = "true" ]] && echo ON || echo OFF)
    # logging=OFF: no log output on the boards at all (printf compiled out, no network log, no UART backend)
    BENCHMARK_QUIET=$([[ $LOG_LEVEL = LF_LOG_LEVEL_OFF ]] && echo ON || echo OFF)

    # lfc generates the configured source into src-gen/<path of the source>/<Program>.
    SRC_GEN=src-gen/$DIR/${LF_MAIN}
    rm -rf $SRC_GEN
    time ${REACTOR_UC_PATH}/ulf/bin/ulfc-dev -n $DIR/${LF_MAIN}.ulf -o $PWD --runtime-symlink
    python3 scripts/benchmark_config.py finish $DIR $SRC_GEN
    # Kconfig overlay of the configuration (TCP: sockets and threads sized to the peers; logging=OFF: no UART log)
    KCONFIG=$PWD/$BUILD_DIR/channel.conf
    mkdir -p $BUILD_DIR
    python3 scripts/benchmark_config.py kconfig $DIR $KCONFIG

    # Federates for a Linux host (federate.json "platform": "native", see native_federates in
    # scripts/benchmark_config.py) are built with native/CMakeLists.txt, each in its own build directory; all other
    # federates are Zephyr firmware from the shared build directory.
    ZEPHYR_FEDERATES=""
    NATIVE_FEDERATES=""
    for fed in $(ls $SRC_GEN); do
        if [[ $(jq -r '.platform | ascii_upcase' $SRC_GEN/${fed}/federate.json) = "NATIVE" ]]; then
            NATIVE_FEDERATES="$NATIVE_FEDERATES $fed"
        else
            ZEPHYR_FEDERATES="$ZEPHYR_FEDERATES $fed"
        fi
    done

    for fed in $NATIVE_FEDERATES; do
        echo "Building ${LF_MAIN}_$fed ($DIR) for POSIX..."
        NATIVE_BUILD_DIR=build/${LF_MAIN}-benchmark-native/${fed}
        time cmake -S native -B $NATIVE_BUILD_DIR -DLF_SRC_GEN_DIR=$PWD/$SRC_GEN -DFEDERATE=${fed} \
            -DBENCHMARK_BUILD_ID=${BUILD_ID} -DLOG_LEVEL=${LOG_LEVEL}
        time cmake --build $NATIVE_BUILD_DIR -j $(nproc)
        ID=$(jq -r .default_interface.ip_address $SRC_GEN/${fed}/federate.json | awk -F. '{print $NF}')
        cp $NATIVE_BUILD_DIR/app $DIR/${ID}-${fed}
        echo "Built ${fed} -> $DIR/${ID}-${fed} (POSIX executable)"
    done

    FIRST=$(echo $ZEPHYR_FEDERATES | awk '{print $1}')
    mkdir -p $FED_SRC_DIR
    CONFIGURED="false"
    for fed in $ZEPHYR_FEDERATES; do
        echo "Building ${LF_MAIN}_$fed ($DIR)..."
        # Copy only changed files (by content) and remove files of the previous federate (see build.sh).
        rsync -r --checksum --delete \
            --exclude reactor-uc --exclude lf_main.c --exclude Include.cmake \
            --exclude CMakeLists.txt --exclude Makefile --exclude federate.json \
            $SRC_GEN/${fed}/ $FED_SRC_DIR/
        if [[ $CONFIGURED = "false" ]]; then
            # Configure once per configuration (after the first federate's sources are in place): the generated
            # code and the build id change (only benchmark.c is recompiled for the id).
            time cmake -B $BUILD_DIR -G Ninja -DLF_MAIN=${LF_MAIN} -DFEDERATE=${FIRST} \
                -DLF_SHARED_FEDERATE_BUILD=ON -DNO_LFC=true -DLF_SRC_GEN_DIR=$PWD/$SRC_GEN \
                -DBENCHMARK_BUILD_ID=${BUILD_ID} -DEXTRA_CONF_FILE=$KCONFIG \
                -DLOG_LEVEL=${LOG_LEVEL} -DCOAP_SEND_QUEUE_SIZE=${COAP_SEND_QUEUE_SIZE} -DCOAP_STATS=${COAP_STATS} \
                -DBENCHMARK_QUIET=${BENCHMARK_QUIET}
            CONFIGURED="true"
            # Kconfig of this configuration next to the configured source: prj.conf, the channel overlay and the
            # merged result that the firmware was built with (the shared build directory is overwritten by the
            # next configuration).
            cp prj.conf $DIR/prj.conf
            cp $KCONFIG $DIR/channel.conf
            cp $BUILD_DIR/zephyr/.config $DIR/zephyr.config
        fi
        ID=$(jq -r .default_interface.ip_address $SRC_GEN/${fed}/federate.json | awk -F. '{print $NF}')
        # The linker output is kept to read the memory usage (or the overflow) of the federate.
        BUILD_LOG=$BUILD_DIR/federate_build.log
        START=$(date +%s.%N)
        if ( set -o pipefail; cmake --build $BUILD_DIR -j $(nproc) 2>&1 | tee $BUILD_LOG ); then
            BUILD_S=$(awk "BEGIN { print $(date +%s.%N) - $START }")
            python3 scripts/benchmark_config.py memory $DIR $ID $BUILD_S $BUILD_DIR $BUILD_LOG
            cp $BUILD_DIR/zephyr/zephyr.bin $DIR/${ID}.bin
            echo "Built ${fed} -> $DIR/${ID}.bin, size: $(du -Ab $DIR/${ID}.bin | awk '{print $1}') bytes"
        elif grep -q "overflowed by" $BUILD_LOG; then
            # Does not fit: record the overflow (static memory analysis) and continue with the next configuration.
            # The other federates are not built; no binaries, so the configuration cannot be run by mistake.
            BUILD_S=$(awk "BEGIN { print $(date +%s.%N) - $START }")
            python3 scripts/benchmark_config.py memory $DIR $ID $BUILD_S $BUILD_DIR $BUILD_LOG
            rm -f $DIR/*.bin
            echo "${fed} does not fit into memory: $DIR is recorded in build.json without binaries"
            break
        else
            exit 1
        fi
    done
done

echo "Done. Per configuration:"
for DIR in $CONFIG_DIRS; do
    echo "  linc-updater -multi-binary -firmware-path $PWD/$DIR"
    echo "  metrics-collector -build $PWD/$DIR"
    for EXE in $(ls $DIR | grep -E '^[0-9]+-'); do
        ID=${EXE%%-*}
        echo "  on the host (192.168.0.$ID): ./$EXE | tee logs/192.168.0.$ID.log  (copy $PWD/$DIR/$EXE)"
    done
done
