// Remote stop, platform-independent part (see remote_stop.h).
#include "remote_stop.h"

#include <stdbool.h>

#include "benchmark.h"

// Written by the LF thread, read by the thread that receives the stop. Word-sized, so a plain volatile access is
// atomic also on the Cortex-M0+ (which has no atomic read-modify-write instructions).
static Action *volatile stop_action = NULL;
static volatile bool federate_ended = false;
static volatile bool stop_requested = false;

void remote_stop_register(Action *action) {
    stop_action = action;
}

void remote_stop_end(void) {
    federate_ended = true;
    stop_action = NULL;
}

remote_stop_result_t remote_stop_request(void) {
    if (federate_ended || stop_requested) {
        return REMOTE_STOP_IGNORED;
    }
    Action *action = stop_action;
    if (action == NULL) {
        return REMOTE_STOP_NOT_STARTED;
    }
    // Only the receiving thread sets the flag, so it needs no lock. Repeated packets (the server sends every stop a
    // few times) do not schedule the action again: it holds one pending event.
    stop_requested = true;
    // Physical actions may be scheduled from other threads (PhysicalAction_schedule locks the action's mutex and
    // the scheduler locks its event queue).
    action->schedule(action, 0, NULL);
    return REMOTE_STOP_SCHEDULED;
}

void remote_stop_reaction(Environment *env) {
    printf("Remote stop: requesting the shutdown of the federation\n");
    record_shutdown_request(env); // like every other shutdown request, see benchmark.h
    env->request_shutdown(env, 0);
}
