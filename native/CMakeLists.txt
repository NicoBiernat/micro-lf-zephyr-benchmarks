# Build of one federate for a Linux host (POSIX), e.g. the Star sender on the Lighthouse VM. Used by
# build_benchmark.sh and build.sh for every federate whose federate.json has "platform": "NATIVE" (see
# scripts/benchmark_config.py, native_federates). The Zephyr federates are built with ../CMakeLists.txt.
#   cmake -S native -B build/<prog>-benchmark-native/<federate> -DLF_SRC_GEN_DIR=<src-gen of the program>
#         -DFEDERATE=<federate> [-DBENCHMARK_BUILD_ID=<id>]
cmake_minimum_required(VERSION 3.20.0)
project(lf-native-federate LANGUAGES C)

set(PLATFORM "POSIX" CACHE STRING "Platform to target")
# The grandmaster on the host must not follow NTP steps of CLOCK_REALTIME during a run (see reactor-uc's POSIX
# platform). NTP still slews CLOCK_MONOTONIC, which is harmless.
set(LF_POSIX_CLOCK "MONOTONIC" CACHE STRING "Clock of reactor-uc's POSIX platform (REALTIME or MONOTONIC)")

if (NOT DEFINED LF_SRC_GEN_DIR OR NOT DEFINED FEDERATE)
  message(FATAL_ERROR "Set LF_SRC_GEN_DIR (src-gen directory of the program) and FEDERATE")
endif()
if (NOT DEFINED LF_MAIN)
  set(LF_MAIN ${FEDERATE}) # only used by lf_setup()
endif()
if (NOT DEFINED LOG_LEVEL)
  set(LOG_LEVEL "LF_LOG_LEVEL_INFO")
endif()

set(TEMPLATE_SRC ${CMAKE_CURRENT_SOURCE_DIR}/../src)

include($ENV{REACTOR_UC_PATH}/cmake/ulfc.cmake)
add_executable(app)
lf_setup()
# The runtime in src-gen is outside of this directory (native/), so add_subdirectory() needs an explicit binary
# directory; lf_build_generated_code() then skips adding it. With --runtime-symlink, resolve the real path as in
# ../CMakeLists.txt.
include(${LF_SRC_GEN_DIR}/${FEDERATE}/Include.cmake)
# The runtime decides from the directory's compile definitions which channels to build (e.g. NETWORK_CHANNEL_COAP:
# the POSIX CoAP channel and libcoap). They are only set on the target by lf_build_generated_code(), after the
# runtime is added below, so set them on the directory first.
add_compile_definitions(${LFC_GEN_COMPILE_DEFS})
get_filename_component(LF_RUNTIME_CMAKELISTS ${RUNTIME_PATH}/CMakeLists.txt REALPATH)
get_filename_component(LF_RUNTIME_REALPATH ${LF_RUNTIME_CMAKELISTS} DIRECTORY)
add_subdirectory(${LF_RUNTIME_REALPATH} reactor-uc)
# CoAP channel on POSIX (libcoap): the transmission parameters of the boards (../src/lf_main.c, ../CMakeLists.txt), so
# a native federate retransmits like its Zephyr peers: 100 ms ACK timeout for /message (RFC 7252 default: 2 s),
# 500 ms for /connect and /disconnect, and the same largest message.
target_compile_definitions(reactor-uc PUBLIC COAP_UDP_IP_CHANNEL_ACK_TIMEOUT_MS=100
                                              COAP_UDP_IP_CHANNEL_CONNECT_ACK_TIMEOUT_MS=500
                                              COAP_UDP_IP_CHANNEL_MAX_MESSAGE_SIZE=96)
lf_build_generated_code(app ${LF_SRC_GEN_DIR}/${FEDERATE} ${TEMPLATE_SRC}/lf_main_posix.c)

target_include_directories(app PRIVATE ${TEMPLATE_SRC})
target_sources(app PRIVATE ${TEMPLATE_SRC}/benchmark.c ${TEMPLATE_SRC}/benchmark_posix.c ${TEMPLATE_SRC}/benchmark.pb.c
                           ${TEMPLATE_SRC}/remote_stop.c ${TEMPLATE_SRC}/frame_pipe_posix.c)
if (DEFINED BENCHMARK_BUILD_ID)
  set_source_files_properties(${TEMPLATE_SRC}/benchmark.c PROPERTIES
                              COMPILE_DEFINITIONS BENCHMARK_BUILD_ID=${BENCHMARK_BUILD_ID}u)
endif()
