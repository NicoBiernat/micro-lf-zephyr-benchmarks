#ifndef LAMPS_H
#define LAMPS_H

/**
 * Driver for the Lighthouse lamps (AVR ATtiny841 running the lamp firmware) on Zephyr.
 *
 * Port of the lamp SPI protocol of linc (linc/src/lamp/mod.rs):
 * - every lamp has its own chip select (CS) and reset pin, all lamps share SPI1 (GP10-12)
 * - a request is 8 bytes: [command, 6 payload bytes, CRC-8/SMBUS over the first 7 bytes]
 * - one transaction: CS low, wait 20 us, write the request, wait 30 us, read the 8-byte response,
 *   wait 2 us, CS high
 * - the response echoes the command (ACK) and ends with a CRC over the first 7 bytes
 *
 * The reset pins are only configured as inputs with pull-up and are never driven low, so the lamps
 * are never reset by this driver.
 *
 * A controller with n lamps has them on the slots 0 ... n-1. n is configured statically (lh_num_lamps() in
 * lighthouse_windows.h), the lamps are not detected. A broken or disconnected lamp only makes its transfers fail
 * (missing ACK or CRC mismatch); the pixel then stays dark and the error can be ignored.
 */

#include <stdbool.h>
#include <stdint.h>
#include "main.h"

#define LAMPS_MAX 6

/** Lamp SPI commands (subset of linc's SpiCommand). */
#define LAMP_CMD_SET_COLOR 1

/**
 * Initialize SPI1, the chip selects and the reset pins for `count` lamps on the slots 0 ... count-1
 * (at most LAMPS_MAX, e.g. lamps_init(lh_num_lamps(node_id()))). Must be called once before any other function.
 * Returns 0 on success or a negative errno if the hardware could not be configured.
 */
int lamps_init(uint8_t count);

/** Number of lamps configured in lamps_init(). */
uint8_t lamps_count(void);

/**
 * Set the color of one lamp (index 0-5) from 8-bit RGB values (0 = off).
 * The color is corrected to the 16-bit PWM values of the lamp like the Lighthouse server does.
 * Returns 0 on success, -EINVAL for an invalid index, or a negative error code of the transfer:
 * -EIO for a missing ACK (command mismatch) and -EBADMSG for a CRC mismatch.
 */
int lamp_set_color(uint8_t lamp_index, uint8_t r, uint8_t g, uint8_t b);

/**
 * Set the color of all lamps (slots 0 ... lamps_count()-1). Returns 0 if all transfers succeeded,
 * otherwise the error of the last failed transfer (the remaining lamps are still set).
 */
int lamps_set_all(uint8_t r, uint8_t g, uint8_t b);

#endif // LAMPS_H
