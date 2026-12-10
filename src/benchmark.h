#ifndef BENCHMARK_H
#define BENCHMARK_H

#define N_MEASUREMENTS 1000 

#include "reactor-uc/reactor-uc.h"
#include <stdbool.h>
#include "main.h"
#include "remote_stop.h" // every federate reactor has a remote stop (physical action)

void send_measurements(void);

// Records one measurement. tardy: the input that produced it was tardy (the same check as for new_tardy), so the
// analysis can count the tardy inputs in the same time window as the latencies. Programs that never check pass false.
bool new_measurement(instant_t logical_time, instant_t physical_time, instant_t physical_time_at_start, bool tardy);
void print_measurements();

// Call directly before lf_start().
void record_lf_start_time(void);

// Call in a startup reaction of every federate: records boot time, physical time and start time of the
// federation, which are uploaded together with the measurements (only the first call per federate counts).
void record_startup(Environment *env);

// Call in a shutdown reaction of every federate: records the physical time and the tag of the shutdown, which are
// uploaded together with the measurements (only the first call per federate counts).
void record_shutdown(Environment *env);
// Call directly before env->request_shutdown() to record the physical time and tag of the request (only the first
// call per federate counts). Federates that do not request the shutdown upload NEVER for the request.
void record_shutdown_request(Environment *env);

// Tardy (STP-violating) inputs: call with the current logical time and the intended time of a late input.
// Without a tardy handler, the runtime runs the reaction body with the late input, so the body can detect it.
// A late input is rescheduled one microstep after the current tag, i.e. usually at the same TIME, so compare
// the full tags, e.g.
//   tag_t tag = env->scheduler->current_tag(env->scheduler);
//   if (lf_tag_compare(in->super.intended_tag, tag) != 0) new_tardy(env->get_logical_time(env), in->super.intended_tag.time);
// The stored tardiness (logical time - intended time) is therefore often 0; the count is what matters.
// Every call is counted. The tardiness (logical time - intended time) of the first N_TARDY calls is stored.
// The count and the stored tardiness values are uploaded together with the measurements (also if the count is 0).
// Inputs that produce a measurement are also flagged in it (new_measurement's tardy), which is what the analysis
// counts; the total here also covers tardy inputs without a measurement (e.g. a late ping in FullyConnected).
// N_TARDY costs 8 bytes of RAM per entry; override it with a compile definition (e.g. -DN_TARDY=0) if RAM is tight.
#ifndef N_TARDY
#define N_TARDY 64
#endif
void new_tardy(instant_t logical_time, instant_t intended_time);

// Clock-sync rounds are recorded automatically (lf_clock_sync_round_observed in lf_main.c) and uploaded together
// with the measurements. N_CLOCK_SYNC records of 40 bytes are kept: the first N_CLOCK_SYNC_HEAD rounds (convergence)
// and the most recent ones. At the default period of 1 s, 128 records cover runs of about 2 minutes completely.
// Override with compile definitions (e.g. -DN_CLOCK_SYNC=32) if RAM is tight; 0 disables recording.
#ifndef N_CLOCK_SYNC
#define N_CLOCK_SYNC 128
#endif
#ifndef N_CLOCK_SYNC_HEAD
#define N_CLOCK_SYNC_HEAD 16
#endif

#endif