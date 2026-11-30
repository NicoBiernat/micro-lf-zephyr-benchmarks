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
#define printf(...) LOG_INF(__VA_ARGS__)
#endif

uint8_t random_byte(void);

// Id of this node (controller): the last byte of its IP address, set by linc-boot. 0 on a Linux host.
uint8_t node_id(void);

#endif
