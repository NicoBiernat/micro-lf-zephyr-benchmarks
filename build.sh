#!/bin/sh

# TODO: create venv if not exists
source .venv/bin/activate

function show_usage_and_exit {
    echo "Usage: ./build.sh [-c] ProgramName"
    echo "-c: clean build (removes build and src-gen directories)"
    echo "Example: src/HelloWorld.ulf -> ./build.sh HelloWorld"
    exit 1
}

function clean {
    echo "Removing src-gen, build and bin for clean build"
    rm -rf src-gen/$1
    rm -rf build/$1
    rm -rf bin/$1
}

case $# in
    1)
        if [[ $1 = "-c" ]]; then
            CLEAN="true"
            clean
            exit 1
        else
            CLEAN="false"
            LF_MAIN=$1
        fi
    ;;
    2)
        if [[ $1 = "-c" ]]; then
            CLEAN="true"
            LF_MAIN=$2
        else
            show_usage_and_exit
        fi
    ;;
    *)
        show_usage_and_exit
esac

# Check if LF program contains "federated reactor"
grep "^\s*federated reactor" src/$LF_MAIN.ulf > /dev/null
retVal=$?
if [[ $retVal -eq 0 ]]; then
    FEDERATED="true"
elif [[ $retVal -eq 1 ]]; then
    FEDERATED="false"
else
    echo "File not found: src/$LF_MAIN.ulf"
    exit 1
fi

set -e

if [[ -z "${REACTOR_UC_PATH}" ]]; then
    echo "REACTOR_UC_PATH environment variable not set! Defaulting to \"/home/nico/git/master-thesis/reactor-uc\""
    export REACTOR_UC_PATH="/home/nico/git/master-thesis/reactor-uc"
fi

echo "REACTOR_UC_PATH=$REACTOR_UC_PATH"
echo "LF_MAIN=$LF_MAIN, CLEAN=$CLEAN, FEDERATED=$FEDERATED"

if [[ $CLEAN = "true" ]]; then
    clean $LF_MAIN
fi

echo "Creating build and bin directory for $LF_MAIN"
BUILD_DIR=build/${LF_MAIN}
BIN_DIR=bin/${LF_MAIN}
mkdir -p $BUILD_DIR
mkdir -p $BIN_DIR

echo "Running lfc for $LF_MAIN..."
time ${REACTOR_UC_PATH}/ulf/bin/ulfc-dev -n src/${LF_MAIN}.ulf -o $PWD --runtime-symlink

if [[ $FEDERATED = "false" ]]; then
    echo "Building as NON-FEDERATED"
    echo "Building $LF_MAIN..."
    time cmake -B $BUILD_DIR -DLF_MAIN=${LF_MAIN} -DNO_LFC=true
    time cmake --build $BUILD_DIR -j $(nproc)
    cp ${BUILD_DIR}/zephyr/zephyr.elf ${BIN_DIR}/${LF_MAIN}.elf
    cp ${BUILD_DIR}/zephyr/zephyr.bin ${BIN_DIR}/${LF_MAIN}.bin
    cp ${BUILD_DIR}/zephyr/zephyr.hex ${BIN_DIR}/${LF_MAIN}.hex
    cp ${BUILD_DIR}/zephyr/zephyr.uf2 ${BIN_DIR}/${LF_MAIN}.uf2
    echo "Successfully built ${LF_MAIN} size: $(du -Ab ${BIN_DIR}/${LF_MAIN}.bin | awk '{print $1}') bytes"
    exit
fi

function copy_federate_artifacts {
    FED=$1
    FED_BUILD_DIR=$2
    FED_BIN_DIR="${BIN_DIR}/${FED}"
    mkdir -p $FED_BIN_DIR
    cp ${FED_BUILD_DIR}/zephyr/zephyr.elf ${FED_BIN_DIR}/${LF_MAIN}_${FED}.elf
    cp ${FED_BUILD_DIR}/zephyr/zephyr.bin ${FED_BIN_DIR}/${LF_MAIN}_${FED}.bin
    cp ${FED_BUILD_DIR}/zephyr/zephyr.hex ${FED_BIN_DIR}/${LF_MAIN}_${FED}.hex
    cp ${FED_BUILD_DIR}/zephyr/zephyr.uf2 ${FED_BIN_DIR}/${LF_MAIN}_${FED}.uf2
    echo "Successfully built ${LF_MAIN}_${fed}, size: $(du -Ab ${FED_BIN_DIR}/${LF_MAIN}_${FED}.bin | awk '{print $1}') bytes"

    if [[ -n "${OUTPUT_IP_BIN}" ]]; then # requires IP based network channels and ulf to generate federate.json (experimental)
        # get ip of federate from generated federate.json
        IP=$(jq -r .default_interface.ip_address src-gen/${LF_MAIN}/${FED}/federate.json)
        cp ${FED_BIN_DIR}/${LF_MAIN}_${FED}.bin ${BIN_DIR}/${IP}.bin
    fi
    if [[ -n "${OUTPUT_ID_BIN}" ]]; then # requires IP based network channels and ulf to generate federate.json (experimental)
        # get id (last byte of IP) of federate from generated federate.json
        ID=$(jq -r .default_interface.ip_address src-gen/${LF_MAIN}/${FED}/federate.json | awk -F. '{print $NF}')
        cp ${FED_BIN_DIR}/${LF_MAIN}_${FED}.bin ${BIN_DIR}/${ID}.bin
    fi
}

echo "Building as FEDERATED"
# federate_address.c: the LF address of every Zephyr federate (see lf_federate_ipv4 in src/lf_main.c). The addresses
# of the source are used as they are: 192.168.1.<id> is pinned to controller <id>.
python3 scripts/benchmark_config.py address src-gen/${LF_MAIN}

# Federates for a Linux host (@platform("NATIVE"), federate.json "platform": "native") are built with
# native/CMakeLists.txt, each in its own build directory; the loops below only build the Zephyr federates.
ZEPHYR_FEDERATES=""
for fed in $(ls src-gen/${LF_MAIN}); do
    if [[ $(jq -r '.platform | ascii_upcase' src-gen/${LF_MAIN}/${fed}/federate.json 2>/dev/null) = "NATIVE" ]]; then
        echo "Building ${LF_MAIN}_$fed for POSIX..."
        NATIVE_BUILD_DIR=$BUILD_DIR/native/${fed}
        time cmake -S native -B $NATIVE_BUILD_DIR -DLF_SRC_GEN_DIR=$PWD/src-gen/${LF_MAIN} -DFEDERATE=${fed}
        time cmake --build $NATIVE_BUILD_DIR -j $(nproc)
        mkdir -p ${BIN_DIR}/${fed}
        cp $NATIVE_BUILD_DIR/app ${BIN_DIR}/${fed}/${LF_MAIN}_${fed}
        echo "Successfully built ${LF_MAIN}_${fed} (POSIX executable ${BIN_DIR}/${fed}/${LF_MAIN}_${fed})"
    else
        ZEPHYR_FEDERATES="$ZEPHYR_FEDERATES $fed"
    fi
done
if [[ -n "${LF_PER_FEDERATE_BUILD}" ]]; then
    echo "Running per-federate build (slow, recompiles kernel and libraries for every federate)"
    for fed in $ZEPHYR_FEDERATES; do
        echo "Building ${LF_MAIN}_$fed..."
        FED_BUILD_DIR=$BUILD_DIR/${fed}
        time cmake -B $FED_BUILD_DIR -DLF_MAIN=${LF_MAIN} -DFEDERATE=${fed} -DNO_LFC=true
        time cmake --build $FED_BUILD_DIR -j $(nproc)
        copy_federate_artifacts $fed $FED_BUILD_DIR
    done
    exit
fi

# Shared build: configure and build the Zephyr kernel and the reactor-uc runtime once, then only
# rebuild the generated code of each federate (copied into federate_src/) and re-link.
# Requires all federates to share Kconfig, devicetree and compile definitions.
# Set LF_PER_FEDERATE_BUILD=1 to build every federate in its own build directory instead.
echo "Running shared build (fast, compiles kernel and libraries only once)"
FED_SRC_DIR=$BUILD_DIR/federate_src
mkdir -p $FED_SRC_DIR
FEDERATES=$ZEPHYR_FEDERATES
CONFIGURED="false"
for fed in $FEDERATES; do
    echo "Building ${LF_MAIN}_$fed (shared build)..."
    # Copy only changed files (by content) and remove files of the previous federate. Without
    # -t, copied files get a new modification time, so the build system recompiles them.
    rsync -r --checksum --delete \
        --exclude reactor-uc --exclude lf_main.c --exclude Include.cmake \
        --exclude CMakeLists.txt --exclude Makefile --exclude federate.json \
        src-gen/${LF_MAIN}/${fed}/ $FED_SRC_DIR/
    if [[ $CONFIGURED = "false" ]]; then
        time cmake -B $BUILD_DIR -G Ninja -DLF_MAIN=${LF_MAIN} -DFEDERATE=${fed} \
            -DLF_SHARED_FEDERATE_BUILD=ON -DNO_LFC=true
        CONFIGURED="true"
    fi
    time cmake --build $BUILD_DIR -j $(nproc)
    copy_federate_artifacts $fed $BUILD_DIR
done
