// Frames from a named pipe for the Lighthouse sender on a Linux host, see frame_pipe.h.
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "frame_pipe.h"

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static uint8_t latest[FRAME_PIPE_SIZE]; // the latest complete frame, under lock
static bool have_frame = false;         // under lock
static bool started = false;
static bool is_fifo = true; // false: a regular file (e.g. for a test), read once

// Reads exactly n bytes; returns false at EOF or on an error (a partial frame at EOF is dropped).
static bool read_full(int fd, uint8_t *buf, size_t n) {
    size_t got = 0;
    while (got < n) {
        ssize_t r = read(fd, buf + got, n - got);
        if (r > 0) {
            got += (size_t)r;
        } else if (r < 0 && errno == EINTR) {
            continue;
        } else {
            return false;
        }
    }
    return true;
}

static void *reader(void *arg) {
    const char *path = arg;
    uint8_t frame[FRAME_PIPE_SIZE];
    unsigned long frames = 0;
    for (;;) {
        // Blocks until a writer opens the pipe (only this thread waits, not the federate).
        int fd = open(path, O_RDONLY);
        if (fd < 0) {
            printf("frame pipe: cannot open %s: %s\n", path, strerror(errno));
            sleep(1);
            continue;
        }
        printf("frame pipe: writer connected to %s\n", path);
        while (read_full(fd, frame, sizeof(frame))) {
            pthread_mutex_lock(&lock);
            memcpy(latest, frame, sizeof(latest));
            have_frame = true;
            pthread_mutex_unlock(&lock);
            frames++;
        }
        close(fd);
        printf("frame pipe: writer closed %s after %lu frames in total, keeping the last frame\n", path, frames);
        if (!is_fifo) {
            return NULL;
        }
    }
    return NULL;
}

void frame_pipe_start(void) {
    if (started) {
        return;
    }
    started = true;
    const char *path = getenv(FRAME_PIPE_ENV);
    if (path == NULL || path[0] == '\0') {
        path = FRAME_PIPE_DEFAULT_PATH;
    }
    struct stat st;
    if (stat(path, &st) != 0) {
        if (mkfifo(path, 0666) != 0) {
            printf("frame pipe: cannot create %s: %s\n", path, strerror(errno));
        }
    } else if (!S_ISFIFO(st.st_mode)) {
        printf("frame pipe: %s exists and is not a named pipe (reading it once as a file)\n", path);
        is_fifo = false;
    }
    // The signal thread of lf_main_posix.c handles SIGINT/SIGTERM: they are blocked in every thread created after it.
    pthread_t thread;
    if (pthread_create(&thread, NULL, reader, (void *)path) != 0) {
        printf("frame pipe: cannot start the reader thread\n");
        return;
    }
    pthread_detach(thread);
    printf("frame pipe: waiting for frames of %d bytes in %s\n", FRAME_PIPE_SIZE, path);
}

bool frame_pipe_latest(uint8_t frame[FRAME_PIPE_SIZE]) {
    pthread_mutex_lock(&lock);
    bool ok = have_frame;
    if (ok) {
        memcpy(frame, latest, FRAME_PIPE_SIZE);
    }
    pthread_mutex_unlock(&lock);
    return ok;
}
