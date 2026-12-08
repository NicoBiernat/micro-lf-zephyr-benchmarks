#ifndef MAIN_H
#define MAIN_H

#include <stdint.h>

#if defined(PLATFORM_POSIX)
// Federate on a Linux host (lf_main_posix.c): printf goes to stdout.
#include <stdio.h>
#else
// Zephyr (lf_main.c): printf goes through the logging subsystem (network log backend).
#include <zephyr/logging/log.h>
#include <zephyr/random/random.h>

#ifndef IS_MAIN_C
    LOG_MODULE_DECLARE(BENCHMARK, CONFIG_LOG_DEFAULT_LEVEL);
#endif

#undef printf
#if defined(BENCHMARK_QUIET)
// logging=OFF (build_benchmark.sh): no output at all; the call is compiled out (if (0)), the arguments stay "used"
#define printf(...)                                                                                                    \
    do {                                                                                                               \
        if (0) {                                                                                                       \
            LOG_INF(__VA_ARGS__);                                                                                      \
        }                                                                                                              \
    } while (0)
#else
#define printf(...) LOG_INF(__VA_ARGS__)
#endif
#endif

uint8_t random_byte(void);

// Id of this node (controller), set by linc-boot: the last byte of its linc address 192.168.1.<id>. 0 on a Linux host.
// Not necessarily the last byte of the federate's LF address (see lf_federate_ipv4 in lf_main.c): lamps and
// windows use this id.
uint8_t node_id(void);

#endif
