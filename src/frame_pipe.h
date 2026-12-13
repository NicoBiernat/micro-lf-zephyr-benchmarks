#ifndef FRAME_PIPE_H
#define FRAME_PIPE_H

// Frames from outside of the federation for the Lighthouse sender (src/Lighthouse.ulf, animation = LH_ANIM_PIPE), e.g.
// the frames of a Lighthouse backend model, written by a bridge into a named pipe (FIFO).
//
// Frame format: LH_ROWS x LH_COLS = 14 x 28 pixels of 3 bytes (R, G, B), row by row from the top row (14th floor),
// each row from left to right: FRAME_PIPE_SIZE = 1176 bytes per frame, no header. The writer should write every frame
// with one write() call: pipe writes of up to PIPE_BUF (4096) bytes are atomic, so the frames never interleave.
//
// A reader thread opens the FIFO (FRAME_PIPE_DEFAULT_PATH, or the path in the environment variable
// FRAME_PIPE_ENV) and creates it if it does not exist. It keeps only the latest complete frame: the sender samples it
// at its own frame rate, so the rate of the writer does not matter. When the writer closes the pipe (EOF), the
// thread opens it again and waits for the next writer; the last frame stays until then. Before the first frame, the
// frame is black.
//
// Only on a Linux host (src/frame_pipe_posix.c, built for native federates by native/CMakeLists.txt). On Zephyr, the
// functions below are stubs: the frame stays black.

#include <stdbool.h>
#include <stdint.h>

#include "lighthouse_windows.h"

#define FRAME_PIPE_SIZE (LH_ROWS * LH_COLS * 3)
#define FRAME_PIPE_DEFAULT_PATH "/tmp/lighthouse-frames"
#define FRAME_PIPE_ENV "LH_FRAME_PIPE"

#ifdef __ZEPHYR__
static inline void frame_pipe_start(void) {
}
static inline bool frame_pipe_latest(uint8_t frame[FRAME_PIPE_SIZE]) {
    (void)frame;
    return false;
}
#else
// Starts the reader thread (once).
void frame_pipe_start(void);
// Copies the latest frame into `frame`; returns false (and leaves `frame` unchanged) before the first frame.
bool frame_pipe_latest(uint8_t frame[FRAME_PIPE_SIZE]);
#endif

#endif // FRAME_PIPE_H
