cmake_minimum_required(VERSION 3.20.0)

set(PLATFORM "ZEPHYR" CACHE STRING "Platform to target")
set(BOARD "w5500_evb_pico")
set(CUSTOM_MAIN ${CMAKE_CURRENT_SOURCE_DIR}/src/lf_main.c)
set(LOG_LEVEL "LF_LOG_LEVEL_WARN")
set(NETWORK_CHANNEL_COAP ON)
add_compile_options(-fstack-usage)

if (NOT DEFINED LF_MAIN)
  set(LF_MAIN "Blinky")
endif()

if (NOT DEFINED LOG_LEVEL)
  set(LOG_LEVEL "LF_LOG_LEVEL_DEBUG")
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

lf_setup()
if (NOT DEFINED NO_LFC)
  lf_run_lfc(OUTPUT_DIR ${CMAKE_CURRENT_SOURCE_DIR}/ FILES src/${LF_MAIN}.ulf)
endif()
if (NOT DEFINED FEDERATE)
  lf_build_generated_code(${LF_MAIN_TARGET} ${CMAKE_CURRENT_SOURCE_DIR}/src-gen/${LF_MAIN} ${CUSTOM_MAIN})
else()
  lf_build_generated_code(${LF_MAIN_TARGET} ${CMAKE_CURRENT_SOURCE_DIR}/src-gen/${LF_MAIN}/${FEDERATE} ${CUSTOM_MAIN})
endif()
