#ifndef BENCHMARK_H
#define BENCHMARK_H

#define LF_LOG_LEVEL_BENCHMARK LF_LOG_LEVEL_ALL
#define N_MEASUREMENTS 1000 

#include "reactor-uc/reactor-uc.h"
#include <stdbool.h>

#include <zephyr/logging/log.h>

#ifndef IS_MAIN_C
    LOG_MODULE_DECLARE(BENCHMARK, CONFIG_LOG_DEFAULT_LEVEL);
#endif

#undef printf
#define printf(...) LOG_INF(__VA_ARGS__)

// defined in lf_main.c:

uint8_t random_byte(void);

bool new_measurement(instant_t logical_time, instant_t physical_time, instant_t physical_time_at_start);
void print_measurements();

#endif