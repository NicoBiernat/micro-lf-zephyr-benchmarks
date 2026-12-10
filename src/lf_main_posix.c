// main() of a federate on a Linux host (POSIX), e.g. the Star sender on the Lighthouse VM (see
// scripts/benchmark_config.py, native_federates). Counterpart of lf_main.c (Zephyr): no watchdog, network setup,
// network log backend or monitors; the log goes to stdout (redirect it, e.g. `| tee logs/192.168.0.1.log`).
#define IS_MAIN_C
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "lf_start.h"
#include "main.h"
#include "benchmark.h"
#include "remote_stop.h"

// Only the boards have a controller id (from their bootloader); a federate on the host must not depend on it
// (the Star sender uses first_receiver_id instead).
uint8_t node_id(void) {
    return 0;
}

uint8_t random_byte(void) {
    return (uint8_t)rand();
}

void lf_exit(void); // reactor-uc (weak default in its POSIX platform)

// Remote stop (see remote_stop.h): SIGINT/SIGTERM request the shutdown of the whole federation instead of only
// ending this process (reactor-uc's own signal handler exits right away, so the boards would run on until their
// timeout). The signals are blocked in every thread and received here, outside of a signal handler, where
// scheduling the physical action is safe. A second signal, or REMOTE_STOP_TIMEOUT_S without the end of the
// federation, exits as before.
static sigset_t stop_signals;

static void *stop_signal_thread(void *arg) {
    (void)arg;
    int sig;
    if (sigwait(&stop_signals, &sig) != 0) {
        return NULL;
    }
    if (remote_stop_request() == REMOTE_STOP_SCHEDULED) {
        printf("Caught signal %d: requesting the shutdown of the federation (again to exit)\n", sig);
        struct timespec timeout = {.tv_sec = REMOTE_STOP_TIMEOUT_S, .tv_nsec = 0};
        sig = sigtimedwait(&stop_signals, NULL, &timeout); // main() returns and ends the process before
        printf(sig > 0 ? "Caught signal %d: exiting\n" : "Shutdown not finished after %d s: exiting\n",
               sig > 0 ? sig : REMOTE_STOP_TIMEOUT_S);
    } else {
        printf("Caught signal %d: exiting\n", sig); // before the startup or after the shutdown
    }
    lf_exit();
    exit(1);
}

int main(void) {
    setvbuf(stdout, NULL, _IOLBF, 0); // line-buffered also when piped into tee
    // Before any other thread exists, so every thread inherits the blocked signals.
    sigemptyset(&stop_signals);
    sigaddset(&stop_signals, SIGINT);
    sigaddset(&stop_signals, SIGTERM);
    pthread_sigmask(SIG_BLOCK, &stop_signals, NULL);
    pthread_t stop_thread;
    if (pthread_create(&stop_thread, NULL, stop_signal_thread, NULL) != 0) {
        printf("Remote stop not available: SIGINT/SIGTERM only end this process\n");
        pthread_sigmask(SIG_UNBLOCK, &stop_signals, NULL); // reactor-uc's handler exits as before
    }
    record_lf_start_time();
    lf_start();
    remote_stop_end(); // a signal during the upload exits right away
    send_measurements();
    return 0;
}
