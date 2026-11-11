#!/bin/sh

# TODO: create venv if not exists
source .venv/bin/activate

function show_usage_and_exit() {
    echo "Usage: ./build.sh [-c] ProgramName"
    echo "-c: enable clean build (removes build and src-gen directories)"
    echo "Example: src/HelloWorld.ulf -> ./build.sh HelloWorld"
    exit 1
}

function clean() {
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

# manual override
#LF_MAIN=TestFed
#FEDERATED=true 
#CLEAN=true

if [[ -z "${REACTOR_UC_PATH}" ]]; then
    echo "REACTOR_UC_PATH environment variable not set! Defaulting to \"/home/nico/git/master-thesis/reactor-uc\""
    export REACTOR_UC_PATH="/home/nico/git/master-thesis/reactor-uc"
fi

echo "REACTOR_UC_PATH=$REACTOR_UC_PATH"
echo "LF_MAIN=$LF_MAIN, CLEAN=$CLEAN, FEDERATED=$FEDERATED"

if [[ $CLEAN = "true" ]]; then
    clean $LF_MAIN
fi

echo "Creating build directory for $LF_MAIN"
BUILD_DIR=build/${LF_MAIN}
mkdir -p $BUILD_DIR

echo "Running lfc for $LF_MAIN..."
time ${REACTOR_UC_PATH}/ulf/bin/ulfc-dev -n src/${LF_MAIN}.ulf -o $PWD --runtime-symlink

if [[ $FEDERATED = "false" ]]; then
    echo "Building as NON-FEDERATED"
    echo "Building $LF_MAIN..."
    time cmake -B $BUILD_DIR -DLF_MAIN=${LF_MAIN} -DNO_LFC=true
    time cmake --build $BUILD_DIR -j $(nproc)
    cp build/${LF_MAIN}/zephyr/zephyr.bin bin/${LF_MAIN}.bin
else
    echo "Building as FEDERATED"
    mkdir -p bin/${LF_MAIN}
    for fed in $(ls src-gen/${LF_MAIN}); do
        echo "Building ${LF_MAIN}_$fed..."
        FED_BUILD_DIR=$BUILD_DIR/${fed}
        time cmake -B $FED_BUILD_DIR -DLF_MAIN=${LF_MAIN} -DFEDERATE=${fed} -DNO_LFC=true
        time cmake --build $FED_BUILD_DIR -j $(nproc)
        # get id of federate from generated federate.json
        ID=$(jq -r .default_interface.ip_address src-gen/${LF_MAIN}/${fed}/federate.json | awk -F. '{print $NF}')
        # TODO: check if ID exists and is in range 1..141
        FED_BIN_PATH="bin/${LF_MAIN}/${ID}.bin"
        cp build/${LF_MAIN}/${fed}/zephyr/zephyr.bin ${FED_BIN_PATH}
        # arm-none-eabi-objcopy -O binary build/${LF_MAIN}/${fed}/zephyr/zephyr.elf ${FED_BIN_PATH}

        echo "Successfully built ${LF_MAIN}_${fed} with ID ${ID} as ${FED_BIN_PATH}, size: $(du -Ab ${FED_BIN_PATH} | awk '{print $1}') bytes"
    done
fi
