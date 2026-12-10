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
get_filename_component(LF_RUNTIME_CMAKELISTS ${RUNTIME_PATH}/CMakeLists.txt REALPATH)
get_filename_component(LF_RUNTIME_REALPATH ${LF_RUNTIME_CMAKELISTS} DIRECTORY)
add_subdirectory(${LF_RUNTIME_REALPATH} reactor-uc)
lf_build_generated_code(app ${LF_SRC_GEN_DIR}/${FEDERATE} ${TEMPLATE_SRC}/lf_main_posix.c)

target_include_directories(app PRIVATE ${TEMPLATE_SRC})
target_sources(app PRIVATE ${TEMPLATE_SRC}/benchmark.c ${TEMPLATE_SRC}/benchmark_posix.c ${TEMPLATE_SRC}/benchmark.pb.c
                           ${TEMPLATE_SRC}/remote_stop.c)
if (DEFINED BENCHMARK_BUILD_ID)
  set_source_files_properties(${TEMPLATE_SRC}/benchmark.c PROPERTIES
                              COMPILE_DEFINITIONS BENCHMARK_BUILD_ID=${BENCHMARK_BUILD_ID}u)
endif()
