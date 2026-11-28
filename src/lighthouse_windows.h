#ifndef LIGHTHOUSE_WINDOWS_H
#define LIGHTHOUSE_WINDOWS_H

#include <stdint.h>

// Which windows (pixels) of the Lighthouse each controller drives, from the lamp server config
// (laser_config.yaml, 2026-11-17).
//
// The tables are indexed by the controller id = last byte of its IP address (192.168.1.<id>):
// controller <id> drives the pixels lh_start[id] ... lh_start[id] + lh_lamps[id] - 1, pixel j on lamp slot j.
// Id 0 has no controller and 0 lamps.
// In a bank, federate bank_index runs on id = (id of the first federate of the bank) + bank_index.
//
// The Lighthouse frame has LH_ROWS x LH_COLS = 14 x 28 pixels, one per window, row by row from the top:
//   pixel p is in row p / LH_COLS (0 = 14th floor) and column p % LH_COLS.

#define LH_ROWS 14
#define LH_COLS 28
#define LH_MAX_ID 141

static const uint16_t lh_start[LH_MAX_ID + 1] = {
      0,   0,   2,   6,   9,  11,  13,  15,  18,  20,  22,  24,
     26,  28,  31,  34,  37,  40,  43,  46,  48,  50,  54,  56,
     60,  63,  66,  68,  71,  74,  77,  81,  84,  87,  91,  94,
     99, 103, 106, 109, 112, 115, 117, 119, 122, 125, 128, 132,
    135, 140, 142, 144, 146, 148, 150, 153, 157, 159, 162, 165,
    168, 170, 172, 174, 176, 178, 181, 184, 186, 189, 193, 196,
    202, 204, 206, 210, 214, 216, 218, 221, 224, 227, 229, 231,
    233, 236, 239, 242, 245, 247, 252, 255, 258, 262, 265, 268,
    270, 273, 275, 277, 280, 284, 286, 289, 291, 294, 297, 300,
    304, 308, 311, 313, 316, 318, 321, 323, 325, 327, 329, 331,
    333, 336, 339, 341, 344, 346, 348, 351, 353, 356, 359, 361,
    364, 367, 370, 373, 376, 378, 381, 385, 387, 389,
};

static const uint8_t lh_lamps[LH_MAX_ID + 1] = {
      0,   2,   4,   3,   2,   2,   2,   3,   2,   2,   2,   2,
      2,   3,   3,   3,   3,   3,   3,   2,   2,   4,   2,   4,
      3,   3,   2,   3,   3,   3,   4,   3,   3,   4,   3,   5,
      4,   3,   3,   3,   3,   2,   2,   3,   3,   3,   4,   3,
      5,   2,   2,   2,   2,   2,   3,   4,   2,   3,   3,   3,
      2,   2,   2,   2,   2,   3,   3,   2,   3,   4,   3,   6,
      2,   2,   4,   4,   2,   2,   3,   3,   3,   2,   2,   2,
      3,   3,   3,   3,   2,   5,   3,   3,   4,   3,   3,   2,
      3,   2,   2,   3,   4,   2,   3,   2,   3,   3,   3,   4,
      4,   3,   2,   3,   2,   3,   2,   2,   2,   2,   2,   2,
      3,   3,   2,   3,   2,   2,   3,   2,   3,   3,   2,   3,
      3,   3,   3,   3,   2,   3,   4,   2,   2,   3,
};

static inline uint16_t lh_start_idx(int id) {
    return (id >= 0 && id <= LH_MAX_ID) ? lh_start[id] : 0;
}

// Number of lamps of controller id (0 for ids without a controller or out of range).
static inline uint8_t lh_num_lamps(int id) {
    return (id >= 0 && id <= LH_MAX_ID) ? lh_lamps[id] : 0;
}

#endif
