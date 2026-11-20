#ifndef MAIN_H
#define MAIN_H

#include <zephyr/logging/log.h>
#include <zephyr/random/random.h>

#ifndef IS_MAIN_C
    LOG_MODULE_DECLARE(BENCHMARK, CONFIG_LOG_DEFAULT_LEVEL);
#endif

#undef printf
#define printf(...) LOG_INF(__VA_ARGS__)

uint8_t random_byte(void);

// Id of this node (controller): the last byte of its IP address, set by linc-boot.
uint8_t node_id(void);

#endif