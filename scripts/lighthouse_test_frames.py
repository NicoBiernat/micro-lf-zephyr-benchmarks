#!/usr/bin/env python3
"""Writes test frames into the frame pipe of the Lighthouse sender (src/Lighthouse.ulf with animation=5, see
src/frame_pipe.h), as a stand-in for the bridge to the Lighthouse backend.

Frame format: 14 x 28 pixels of 3 bytes (R, G, B), row by row from the top row, 1176 bytes, one write() per frame.

Patterns:
  rows    one lit row (top to bottom, one row per step): shows the row order (row 0 = 14th floor)
  columns one lit column (left to right): shows the column order
  ids     every window gets a color from its index (no animation): compare single rooms with the expected color

  scripts/lighthouse_test_frames.py rows                  # into /tmp/lighthouse-frames (or $LH_FRAME_PIPE)
  scripts/lighthouse_test_frames.py columns --fps 10 --pipe /tmp/lighthouse-frames
"""
import argparse
import os
import time

ROWS, COLS = 14, 28


def frame(pattern, step):
    px = bytearray(ROWS * COLS * 3)
    for row in range(ROWS):
        for col in range(COLS):
            i = 3 * (row * COLS + col)
            if pattern == "rows" and row == step % ROWS:
                px[i:i + 3] = b"\xff\x78\x00"
            elif pattern == "columns" and col == step % COLS:
                px[i:i + 3] = b"\x00\x78\xff"
            elif pattern == "ids":
                idx = row * COLS + col
                px[i:i + 3] = bytes(((idx * 37) % 256, (idx * 91) % 256, (idx * 13) % 256))
    return bytes(px)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pattern", choices=["rows", "columns", "ids"])
    ap.add_argument("--pipe", default=os.environ.get("LH_FRAME_PIPE") or "/tmp/lighthouse-frames")
    ap.add_argument("--fps", type=float, default=4, help="frames per second (the sender samples at its own rate)")
    ap.add_argument("--frames", type=int, default=0, help="number of frames (0: until Ctrl-C)")
    args = ap.parse_args()
    if not os.path.exists(args.pipe):
        os.mkfifo(args.pipe)
    print(f"Writing {args.pattern} frames to {args.pipe} (blocks until the sender reads)")
    fd = os.open(args.pipe, os.O_WRONLY)
    step = 0
    try:
        while args.frames == 0 or step < args.frames:
            os.write(fd, frame(args.pattern, step))  # one write per frame: atomic in a pipe (<= PIPE_BUF)
            step += 1
            time.sleep(1 / args.fps)
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        os.close(fd)
    print(f"{step} frames written")


if __name__ == "__main__":
    main()
