// main() of a federate on a Linux host (POSIX), e.g. the Star sender on the Lighthouse VM (see
// scripts/benchmark_config.py, native_federates). Counterpart of lf_main.c (Zephyr): no watchdog, network setup,
// network log backend or monitors; the log goes to stdout (redirect it, e.g. `| tee logs/192.168.0.1.log`).
#define IS_MAIN_C
#include <stdio.h>
#include <stdlib.h>

#include "lf_start.h"
#include "main.h"
#include "benchmark.h"

// Only the boards have a controller id (from their bootloader); a federate on the host must not depend on it
// (the Star sender uses first_receiver_id instead).
uint8_t node_id(void) {
    return 0;
}

uint8_t random_byte(void) {
    return (uint8_t)rand();
}

int main(void) {
    setvbuf(stdout, NULL, _IOLBF, 0); // line-buffered also when piped into tee
    record_lf_start_time();
    lf_start();
    send_measurements();
    return 0;
}
