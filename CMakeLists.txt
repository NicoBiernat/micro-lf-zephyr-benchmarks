cmake_minimum_required(VERSION 3.20.0)

set(PLATFORM "ZEPHYR" CACHE STRING "Platform to target")
set(BOARD "w5500_evb_pico")
set(CUSTOM_MAIN ${CMAKE_CURRENT_SOURCE_DIR}/src/lf_main.c)
add_compile_options(-fstack-usage)

if (NOT DEFINED LF_MAIN)
  set(LF_MAIN "Blinky")
endif()

if (NOT DEFINED LOG_LEVEL)
  set(LOG_LEVEL "LF_LOG_LEVEL_INFO")
endif()

include($ENV{REACTOR_UC_PATH}/cmake/ulfc.cmake)

find_package(Zephyr REQUIRED HINTS ${CMAKE_CURRENT_SOURCE_DIR}/deps/zephyr)
project(reactor-uc-zephyr)

# ccache: Zephyr already compiles through ccache if it is installed (RULE_LAUNCH_COMPILE, see
# deps/zephyr/cmake/modules/ccache.cmake). By default, ccache hashes absolute paths and the working
# directory, so objects cannot be shared between federates, which are built in different build
# directories (build/<LF_MAIN>/<federate>). Rewriting absolute paths below this project relative to
# the build directory (base_dir) and not hashing the working directory (hash_dir) lets all federates
# reuse the compiled Zephyr kernel, drivers and libraries. Settings are passed on the ccache command
# line (supported since ccache 4.8), so no global ccache configuration is changed.
find_program(CCACHE_PROGRAM ccache)
if(CCACHE_PROGRAM AND NOT USE_CCACHE STREQUAL "0")
    set_property(GLOBAL PROPERTY RULE_LAUNCH_COMPILE
        "${CCACHE_PROGRAM} base_dir=${CMAKE_CURRENT_SOURCE_DIR} hash_dir=false")

    # Zephyr writes the absolute path of the build directory into a comment of the generated
    # devicetree header, which is included by almost every file. The differing header content makes
    # ccache's fast direct mode miss for every federate and fall back to running the preprocessor for
    # every file. Replace the path with a placeholder. The header is only rewritten by Zephyr when
    # the devicetree changes, so this does not cause rebuilds on reconfiguration.
    set(DT_GENERATED_HEADER ${CMAKE_BINARY_DIR}/zephyr/include/generated/zephyr/devicetree_generated.h)
    if(EXISTS ${DT_GENERATED_HEADER})
        file(READ ${DT_GENERATED_HEADER} DT_GENERATED_CONTENT)
        string(FIND "${DT_GENERATED_CONTENT}" "${CMAKE_BINARY_DIR}" DT_BUILD_DIR_POS)
        if(NOT DT_BUILD_DIR_POS EQUAL -1)
            string(REPLACE "${CMAKE_BINARY_DIR}" "<build-dir>" DT_GENERATED_CONTENT "${DT_GENERATED_CONTENT}")
            file(WRITE ${DT_GENERATED_HEADER} "${DT_GENERATED_CONTENT}")
        endif()
    endif()
endif()

set(LF_MAIN_TARGET app)
target_include_directories(app PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)

# Generated code of the program. build_benchmark.sh generates every configuration into its own directory
# (src-gen/builds/<configuration>/<LF_MAIN>) and passes it.
if (NOT DEFINED LF_SRC_GEN_DIR)
  set(LF_SRC_GEN_DIR ${CMAKE_CURRENT_SOURCE_DIR}/src-gen/${LF_MAIN})
endif()

lf_setup()
if (NOT DEFINED NO_LFC)
  lf_run_lfc(OUTPUT_DIR ${CMAKE_CURRENT_SOURCE_DIR}/ FILES src/${LF_MAIN}.ulf)
endif()
if (NOT DEFINED FEDERATE)
  lf_build_generated_code(${LF_MAIN_TARGET} ${LF_SRC_GEN_DIR} ${CUSTOM_MAIN})
elseif (LF_SHARED_FEDERATE_BUILD)
  # Shared build of all federates of a program (see build.sh): the Zephyr kernel, its libraries and
  # the reactor-uc runtime are built once in this build directory. build.sh copies the generated code
  # of one federate after the other into federate_src/ and rebuilds, which only recompiles the
  # federate's own code and re-runs Zephyr's link. This requires all federates to share Kconfig,
  # devicetree and the generated compile definitions (FEDERATE is the first federate, whose
  # Include.cmake provides them).
  include(${LF_SRC_GEN_DIR}/${FEDERATE}/Include.cmake)

  # Use the real location of the runtime and a fixed binary directory, so the runtime does not depend
  # on which federate is built. With --runtime-symlink, the entries of src-gen/.../reactor-uc are
  # symlinks into REACTOR_UC_PATH, so resolve the runtime's CMakeLists.txt.
  get_filename_component(LF_RUNTIME_CMAKELISTS ${RUNTIME_PATH}/CMakeLists.txt REALPATH)
  get_filename_component(LF_RUNTIME_REALPATH ${LF_RUNTIME_CMAKELISTS} DIRECTORY)
  add_subdirectory(${LF_RUNTIME_REALPATH} reactor-uc)
  target_compile_definitions(reactor-uc PUBLIC LF_LOG_LEVEL_ALL=${LOG_LEVEL})
  target_compile_definitions(reactor-uc PUBLIC ${LFC_GEN_COMPILE_DEFS})

  # CONFIGURE_DEPENDS: re-run CMake automatically when the set of files changes between federates
  # (e.g. Runner.c vs. Worker.c).
  set(LF_FEDERATE_SRC_DIR ${CMAKE_BINARY_DIR}/federate_src)
  file(GLOB_RECURSE LF_FEDERATE_SOURCES CONFIGURE_DEPENDS ${LF_FEDERATE_SRC_DIR}/*.c)
  if (NOT LF_FEDERATE_SOURCES)
    message(FATAL_ERROR "No federate sources in ${LF_FEDERATE_SRC_DIR}. Use build.sh for shared federate builds.")
  endif()
  # Use the source order of lfc's Include.cmake (lf_federate.c, reactor files, lf_start.c), so the
  # code is linked in the same order (same memory layout) as in a per-federate build.
  list(SORT LF_FEDERATE_SOURCES)
  foreach(LF_FILE lf_federate.c lf_start.c)
    list(REMOVE_ITEM LF_FEDERATE_SOURCES ${LF_FEDERATE_SRC_DIR}/${LF_FILE})
  endforeach()
  set(LF_FEDERATE_SOURCES
      ${LF_FEDERATE_SRC_DIR}/lf_federate.c ${LF_FEDERATE_SOURCES} ${LF_FEDERATE_SRC_DIR}/lf_start.c)
  target_sources(${LF_MAIN_TARGET} PRIVATE ${CUSTOM_MAIN} ${LF_FEDERATE_SOURCES})
  target_include_directories(${LF_MAIN_TARGET} PRIVATE ${LF_FEDERATE_SRC_DIR})
  target_link_libraries(${LF_MAIN_TARGET} PUBLIC reactor-uc)
else()
  lf_build_generated_code(${LF_MAIN_TARGET} ${LF_SRC_GEN_DIR}/${FEDERATE} ${CUSTOM_MAIN})
  # The federate's LF address (generated next to its code, see lf_federate_ipv4 in lf_main.c). The shared build
  # picks it up with the other federate sources.
  if (EXISTS ${LF_SRC_GEN_DIR}/${FEDERATE}/federate_address.c)
    target_sources(${LF_MAIN_TARGET} PRIVATE ${LF_SRC_GEN_DIR}/${FEDERATE}/federate_address.c)
  endif()
endif()

# Lighthouse lamp driver (SPI1), usable from all LF programs via #include "lamps.h"
target_sources(${LF_MAIN_TARGET} PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src/lamps.c)
# Benchmarking code, usable from all LF programs via #include "benchmark.h" (platform part: benchmark_zephyr.c;
# federates on a Linux host use native/CMakeLists.txt with benchmark_posix.c)
target_sources(${LF_MAIN_TARGET} PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src/benchmark.c)
target_sources(${LF_MAIN_TARGET} PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src/benchmark_zephyr.c)
# The upload message (proto/benchmark.proto, generated with scripts/gen_proto.sh), encoded with reactor-uc's nanopb
target_sources(${LF_MAIN_TARGET} PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src/benchmark.pb.c)
# Remote stop of the federation (src/remote_stop.h, src/lib/RemoteStop.ulf)
target_sources(${LF_MAIN_TARGET} PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src/remote_stop.c)
# Build id of the configuration (build_benchmark.sh), uploaded with the measurements. Only benchmark.c depends on
# it, so a new id recompiles only this file.
if (DEFINED BENCHMARK_BUILD_ID)
  set_source_files_properties(${CMAKE_CURRENT_SOURCE_DIR}/src/benchmark.c PROPERTIES
                              COMPILE_DEFINITIONS BENCHMARK_BUILD_ID=${BENCHMARK_BUILD_ID}u)
endif()
# No log output at all (build_benchmark.sh with logging=OFF): printf of the programs and lf_main.c is compiled out
# (main.h) and the network log backend is not started (lf_main.c); the Kconfig overlay turns off the UART backend.
# Passed on every configure by build_benchmark.sh, so the shared CMake cache does not keep it.
if (BENCHMARK_QUIET)
  target_compile_definitions(${LF_MAIN_TARGET} PRIVATE BENCHMARK_QUIET=1)
endif()

# CoAP channel: /connect and /disconnect get a longer ACK timeout than /message (COAP_ACK_TIMEOUT_MS in lf_main.c,
# 30 ms at the time). The first exchange with a peer includes ARP resolution and may hit a peer that is still booting;
# with 30 ms and one retransmission, a /connect had at most ~75 ms and timed out (-116) on every federate.
if (TARGET reactor-uc)
  target_compile_definitions(reactor-uc PUBLIC COAP_UDP_IP_CHANNEL_CONNECT_ACK_TIMEOUT_MS=500)
  # Largest serialized FederateMessage the apps send (payloads up to ~64 B; all apps here send <= 32 B). Every send
  # queue slot of every channel holds one; larger messages fail with an error.
  target_compile_definitions(reactor-uc PUBLIC COAP_UDP_IP_CHANNEL_MAX_MESSAGE_SIZE=96)
  # TCP channel (reactor-uc >= 157a91f4): the same largest message as CoAP for its read and write buffer (default
  # 1024 B each); the receive-thread stack stays at reactor-uc's 2 KB (128 B of it unused). A 1-KB stack overflows:
  # the TCP client resets in connect() (TCPDBG runs 2026-12-11); with 2 KB the client's receive thread used at most
  # 812 B (stack_other of the runtime record, an upper bound). Saves ~1.9 KB per TCP peer (9.2 KB before, T1.5).
  target_compile_definitions(reactor-uc PUBLIC TCP_IP_CHANNEL_BUFFERSIZE=96 TCP_IP_CHANNEL_RECV_THREAD_STACK_SIZE=2048)
  # Messages per channel that are sent without waiting for the previous ACK (98 B each per channel). A lost message
  # or ACK only blocks the runtime once the queue is full. FullyConnected (120 peers) needs 1 to fit into RAM.
  # build_benchmark.sh passes the coap_send_queue of the configuration (1 for FullyConnected with >= 80 workers)
  if (NOT DEFINED COAP_SEND_QUEUE_SIZE)
    set(COAP_SEND_QUEUE_SIZE 4)
  endif()
  target_compile_definitions(reactor-uc PUBLIC COAP_UDP_IP_CHANNEL_SEND_QUEUE_SIZE=${COAP_SEND_QUEUE_SIZE})
  # Diagnostics of the CoAP channel (≈ 136 B per channel): every channel prints its ACK times, send waits, duplicates
  # and handler times to the log when it is freed. Only log output: the CoAP totals of the uploaded runtime record do
  # not depend on it. build_benchmark.sh passes the coap_stats of the configuration (default off; on in the builds
  # before 2026-12-04, i.e. T1.1-T1.3, T1.6, T1.8).
  if (NOT DEFINED COAP_STATS)
    set(COAP_STATS OFF)
  endif()
  if (COAP_STATS)
    target_compile_definitions(reactor-uc PUBLIC COAP_UDP_IP_CHANNEL_STATS=1)
  endif()
endif()
