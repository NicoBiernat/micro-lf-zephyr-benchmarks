#ifndef LIGHTHOUSE_ANIMATIONS_H
#define LIGHTHOUSE_ANIMATIONS_H

/**
 * Animations of the Lighthouse demo (Lighthouse.ulf), computed by the sender for every frame.
 *
 * Every animation is a pure function of the elapsed logical time t of the frame and the window (row, col) of the
 * 14 x 28 facade (row 0 at the top, see lighthouse_windows.h). So the frame of a tag does not depend on the frames
 * before it, the speed of an animation does not depend on the frame period, and a torn frame (a room that shows its
 * chunk late) is a deviation from an exactly known image.
 *
 * Platform independent (no Zephyr, no LF), so it also runs in a host test.
 */

#include <stdint.h>
#include "lighthouse_windows.h"

#define LH_MS(x) ((int64_t)(x) * 1000000LL)

// Values of the parameter `animation` of Lighthouse.ulf.
#define LH_ANIM_CYCLE 0  // all of the below, one after the other, each for cycle_time
#define LH_ANIM_WAVE 1   // diagonal rainbow wave
#define LH_ANIM_TEXT 2   // scrolling text
#define LH_ANIM_COLORS 3 // one color for the whole building, a new one every LH_COLOR_STEP
#define LH_ANIM_BAR 4    // the bar of Star: one floor down every LH_BAR_STEP
#define LH_NUM_ANIMS 4   // animations in the cycle (1 ... LH_NUM_ANIMS)
#define LH_ANIM_PIPE 5   // no animation: the frames come from a named pipe (frame_pipe.h), not in the cycle

#define LH_FADE LH_MS(1000)        // cross-fade between two animations of the cycle
#define LH_WAVE_CYCLE LH_MS(4000)  // the wave passes one hue cycle through a window in this time
#define LH_WAVE_CELLS 42           // spatial length of one hue cycle (in windows along the diagonal)
#define LH_COLOR_STEP LH_MS(1000)  // the color animation changes the color this often (no fast flashing)
#define LH_BAR_STEP LH_MS(250)     // the bar moves one floor down this often
#define LH_TEXT_STEP LH_MS(100)    // the text moves one window to the left this often
#define LH_TEXT "LINGUA FRANCA"
#define LH_TEXT_ROW 3              // top row of the 7 rows of the text (the usable rows are 1 ... 12)
#define LH_TEXT_GAP LH_COLS        // empty windows between the end and the next start of the text

typedef struct {
    uint8_t r, g, b;
} lh_rgb_t;

// A fully saturated color of hue h in [0, 1536) (6 sectors of 256).
static inline lh_rgb_t lh_hue(int32_t h) {
    h %= 1536;
    if (h < 0) h += 1536;
    uint8_t up = (uint8_t)(h & 0xFF), down = (uint8_t)(255 - up);
    switch (h >> 8) {
        case 0: return (lh_rgb_t){255, up, 0};
        case 1: return (lh_rgb_t){down, 255, 0};
        case 2: return (lh_rgb_t){0, 255, up};
        case 3: return (lh_rgb_t){0, down, 255};
        case 4: return (lh_rgb_t){up, 0, 255};
        default: return (lh_rgb_t){255, 0, down};
    }
}

// The color that stands out most against c: the opposite hue at full brightness; for dark colors and dark grays
// white, for bright grays and white black (their opposite hue would be gray again). Used by the receivers to mark a
// late frame.
static inline lh_rgb_t lh_complement(lh_rgb_t c) {
    int max = c.r > c.g ? (c.r > c.b ? c.r : c.b) : (c.g > c.b ? c.g : c.b);
    int min = c.r < c.g ? (c.r < c.b ? c.r : c.b) : (c.g < c.b ? c.g : c.b);
    if (max < 64 || (max - min < 48 && max < 160)) return (lh_rgb_t){255, 255, 255};
    if (max - min < 48) return (lh_rgb_t){0, 0, 0};
    // max + min - x mirrors every channel around the middle of the color: the hue rotates by 180 degrees
    int r = max + min - c.r, g = max + min - c.g, b = max + min - c.b;
    int m = r > g ? (r > b ? r : b) : (g > b ? g : b);
    return (lh_rgb_t){(uint8_t)(r * 255 / m), (uint8_t)(g * 255 / m), (uint8_t)(b * 255 / m)};
}

// 5 x 7 font for A ... Z: 7 rows per letter, bit 4 is the leftmost column.
static const uint8_t lh_font[26][7] = {
    {0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}, // A
    {0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E}, // B
    {0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E}, // C
    {0x1E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1E}, // D
    {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F}, // E
    {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10}, // F
    {0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F}, // G
    {0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}, // H
    {0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E}, // I
    {0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C}, // J
    {0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11}, // K
    {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F}, // L
    {0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11}, // M
    {0x11, 0x11, 0x19, 0x15, 0x13, 0x11, 0x11}, // N
    {0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}, // O
    {0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10}, // P
    {0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D}, // Q
    {0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11}, // R
    {0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E}, // S
    {0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}, // T
    {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}, // U
    {0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04}, // V
    {0x11, 0x11, 0x11, 0x15, 0x15, 0x15, 0x0A}, // W
    {0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11}, // X
    {0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04}, // Y
    {0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F}, // Z
};

// Diagonal rainbow wave: the hue changes along the diagonal (row + col) and moves to the bottom right.
static inline lh_rgb_t lh_wave(int64_t t, int row, int col) {
    int32_t space = (int32_t)((row + col) * 1536 / LH_WAVE_CELLS);
    int32_t time = (int32_t)((t % LH_WAVE_CYCLE) * 1536 / LH_WAVE_CYCLE);
    return lh_hue(space - time);
}

// Scrolling text from right to left, in rainbow colors along the text, on a dark background.
static inline lh_rgb_t lh_text(int64_t t, int row, int col) {
    static const char text[] = LH_TEXT;
    const int len = (int)sizeof(text) - 1, width = len * 6 - 1; // 5 columns per letter, 1 between letters
    int y = row - LH_TEXT_ROW;
    if (y < 0 || y >= 7) return (lh_rgb_t){0, 0, 0};
    // x: column in the text. At t = 0 the text is just right of the facade; it moves one column per step to the left
    // and starts again LH_TEXT_GAP columns after its end.
    const int64_t period = width + LH_TEXT_GAP;
    int x = (int)((((col - LH_COLS + t / LH_TEXT_STEP) % period) + period) % period);
    if (x >= width || x % 6 == 5) return (lh_rgb_t){0, 0, 0};
    char ch = text[x / 6];
    if (ch < 'A' || ch > 'Z') return (lh_rgb_t){0, 0, 0};
    if (!(lh_font[ch - 'A'][y] & (0x10 >> (x % 6)))) return (lh_rgb_t){0, 0, 0};
    return lh_hue(x * 1536 / width);
}

// One color for the whole building, a new one every LH_COLOR_STEP (8 hues, consecutive ones far apart).
static inline lh_rgb_t lh_colors(int64_t t, int row, int col) {
    (void)row;
    (void)col;
    int k = (int)((t / LH_COLOR_STEP) % 8);
    return lh_hue(((k * 3) % 8) * 192);
}

// The bar of Star: an orange floor that moves down one floor every LH_BAR_STEP.
static inline lh_rgb_t lh_bar(int64_t t, int row, int col) {
    (void)col;
    return row == (int)((t / LH_BAR_STEP) % 14) ? (lh_rgb_t){255, 120, 0} : (lh_rgb_t){0, 0, 0};
}

static inline lh_rgb_t lh_animation(int anim, int64_t t, int row, int col) {
    switch (anim) {
        case LH_ANIM_WAVE: return lh_wave(t, row, col);
        case LH_ANIM_TEXT: return lh_text(t, row, col);
        case LH_ANIM_COLORS: return lh_colors(t, row, col);
        default: return lh_bar(t, row, col);
    }
}

static inline uint8_t lh_mix(uint8_t a, uint8_t b, int64_t w, int64_t total) {
    return (uint8_t)((a * (total - w) + b * w) / total);
}

/**
 * The color of window (row, col) at the elapsed logical time t. With LH_ANIM_CYCLE, every animation is shown for
 * cycle_time (each from its own time 0), and the last LH_FADE of it fades into the next one.
 */
static inline lh_rgb_t lh_frame(int anim, int64_t cycle_time, int64_t t, int row, int col) {
    if (anim != LH_ANIM_CYCLE) return lh_animation(anim, t, row, col);
    int64_t slot = t / cycle_time, local = t % cycle_time;
    int cur = 1 + (int)(slot % LH_NUM_ANIMS), next = 1 + (int)((slot + 1) % LH_NUM_ANIMS);
    lh_rgb_t a = lh_animation(cur, local, row, col);
    int64_t fade = cycle_time / 4 < LH_FADE ? cycle_time / 4 : LH_FADE;
    int64_t w = local - (cycle_time - fade); // time into the fade
    if (w <= 0) return a;
    lh_rgb_t b = lh_animation(next, 0, row, col); // the first frame of the next animation
    return (lh_rgb_t){lh_mix(a.r, b.r, w, fade), lh_mix(a.g, b.g, w, fade), lh_mix(a.b, b.b, w, fade)};
}

#endif // LIGHTHOUSE_ANIMATIONS_H
