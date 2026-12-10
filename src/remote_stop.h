#ifndef REMOTE_STOP_H
#define REMOTE_STOP_H

// Remote stop of a running federation (also of demos that would otherwise run until their timeout).
//
// A stop request is an external event, so it enters the program through a physical action. Every federate reactor
// (the reactor instantiated at the top level of a federated program) has one:
//
//     physical action remote_stop
//     reaction(startup) -> remote_stop {=
//         remote_stop_register((Action *)remote_stop);
//         ...
//     =}
//     reaction(remote_stop) {=
//         remote_stop_reaction(env);
//     =}
//
// The startup reaction does not schedule the action, but it hands it to code outside of the program, which may
// schedule it: like any reaction that passes an action to another thread, it declares the action as an effect.
// The action and its reaction are inlined instead of a RemoteStop child reactor, which cost about twice the RAM
// (912 vs. 376 B per federate: the child's reactor struct and its own startup trigger and event).
// main() calls remote_stop_end() after lf_start() returns. The platform part triggers the stop:
// - Zephyr (lf_main.c): a UDP packet with REMOTE_STOP_MAGIC to port REMOTE_STOP_PORT, received by a callback in the
//   network receive thread (no thread or stack of its own). Before the startup, the board reboots right away;
//   after a scheduled stop, it reboots after REMOTE_STOP_TIMEOUT_S if lf_start() has not returned by then.
// - POSIX (lf_main_posix.c): SIGINT/SIGTERM, received by a thread with sigwait().
// The action's reaction requests the shutdown of the federation (the shutdown coordinator forwards it to the
// neighbors), so the normal end path runs and the measurements up to then are still uploaded.
// Sent by scripts/run_benchmarks.py (Ctrl-C during a run, or --stop <build>).

#include "reactor-uc/reactor-uc.h"

#define REMOTE_STOP_PORT 7777
// The whole payload of a stop packet (without the terminating zero). Not a secret, only protection against
// unrelated packets to the port. Must match REMOTE_STOP_MAGIC in scripts/run_benchmarks.py.
#define REMOTE_STOP_MAGIC "LF-REMOTE-STOP-v1"
#define REMOTE_STOP_TIMEOUT_S 15

typedef enum {
    REMOTE_STOP_SCHEDULED,   // the stop action was scheduled (only for the first request)
    REMOTE_STOP_NOT_STARTED, // no federate has started yet: nothing to save, reboot/exit right away
    REMOTE_STOP_IGNORED,     // already requested, or lf_start() returned already (e.g. the federate is uploading)
} remote_stop_result_t;

// Called in the startup reaction of the federate reactor.
void remote_stop_register(Action *action);
// The body of reaction(remote_stop): records and requests the shutdown of the federation.
void remote_stop_reaction(Environment *env);
// Called by main() after lf_start() returned: later requests are ignored.
void remote_stop_end(void);

// Called by the platform part, from any thread (not from an interrupt).
remote_stop_result_t remote_stop_request(void);

#endif
