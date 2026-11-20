#include "lamps.h"

#include <errno.h>
#include <stddef.h>
#include <zephyr/device.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/spi.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>

#define LAMP_SPI_PACKET_SIZE 8
#define LAMP_SPI_FREQUENCY_HZ 500000 // same as linc (higher frequencies cause transmission errors)

// timing of a transaction (linc: SPI_WAIT_TIME_US and the delays around it)
#define LAMP_DELAY_BEFORE_WRITE_US 20
#define LAMP_DELAY_BEFORE_READ_US 30
#define LAMP_DELAY_AFTER_READ_US 2

// pins of the network controller board (linc/src/platform/rp2040/init.rs)
static const gpio_pin_t cs_pins[LAMPS_MAX] = {15, 13, 8, 6, 4, 2};
static const gpio_pin_t reset_pins[LAMPS_MAX] = {22, 14, 9, 7, 5, 3};

static const struct device *const gpio = DEVICE_DT_GET(DT_NODELABEL(gpio0));
static const struct device *const spi = DEVICE_DT_GET(DT_NODELABEL(spi1));

// CS is controlled manually (cs.gpio.port = NULL), because it must stay low over the write, the wait
// and the read of one transaction.
static const struct spi_config spi_cfg = {
    .frequency = LAMP_SPI_FREQUENCY_HZ,
    .operation = SPI_OP_MODE_MASTER | SPI_WORD_SET(8) | SPI_TRANSFER_MSB, // SPI mode 0 (CPOL=0, CPHA=0)
    .slave = 0,
};

static uint8_t num_lamps = 0;

static uint8_t crc8_smbus(const uint8_t *data, size_t length) {
    uint8_t crc = 0;
    for (size_t i = 0; i < length; i++) {
        crc ^= data[i];
        for (uint8_t bit = 0; bit < 8; bit++) {
            crc = (crc & 0x80) ? (uint8_t)((crc << 1) ^ 0x07) : (uint8_t)(crc << 1);
        }
    }
    return crc;
}

/**
 * Convert an 8-bit color channel to the 16-bit PWM value of the lamp: value^2 * factor.
 * The factors (red 1.0, green 0.3, blue 0.2) balance the brightness of the LEDs. Integer arithmetic,
 * because the RP2040 has no FPU; the maximum 255^2 = 65025 fits into 16 bits.
 */
static uint16_t color_correct(uint8_t value, uint32_t factor_tenths) {
    return (uint16_t)(((uint32_t)value * value * factor_tenths) / 10);
}

static void put_u16_be(uint8_t *out, uint16_t value) {
    out[0] = (uint8_t)(value >> 8);
    out[1] = (uint8_t)(value & 0xFF);
}

/** One request/response transaction with the lamp at lamp_index. */
static int lamp_transfer(uint8_t lamp_index, uint8_t request[LAMP_SPI_PACKET_SIZE],
                         uint8_t response[LAMP_SPI_PACKET_SIZE]) {
    request[LAMP_SPI_PACKET_SIZE - 1] = crc8_smbus(request, LAMP_SPI_PACKET_SIZE - 1);

    const struct spi_buf tx_buf = {.buf = request, .len = LAMP_SPI_PACKET_SIZE};
    const struct spi_buf_set tx = {.buffers = &tx_buf, .count = 1};
    const struct spi_buf rx_buf = {.buf = response, .len = LAMP_SPI_PACKET_SIZE};
    const struct spi_buf_set rx = {.buffers = &rx_buf, .count = 1};

    gpio_pin_set_raw(gpio, cs_pins[lamp_index], 0); // CS active low
    k_busy_wait(LAMP_DELAY_BEFORE_WRITE_US);
    int ret = spi_write(spi, &spi_cfg, &tx);
    if (ret == 0) {
        k_busy_wait(LAMP_DELAY_BEFORE_READ_US);
        ret = spi_read(spi, &spi_cfg, &rx);
    }
    k_busy_wait(LAMP_DELAY_AFTER_READ_US);
    gpio_pin_set_raw(gpio, cs_pins[lamp_index], 1);

    if (ret < 0) {
        return ret;
    }
    if (response[0] != request[0]) {
        return -EIO; // no ACK: command mismatch (e.g. lamp broken or not connected)
    }
    if (crc8_smbus(response, LAMP_SPI_PACKET_SIZE) != 0) {
        return -EBADMSG; // CRC over all 8 bytes (incl. the CRC byte) is 0 for a valid response
    }
    return 0;
}

int lamps_init(uint8_t count) {
    num_lamps = count < LAMPS_MAX ? count : LAMPS_MAX;
    if (!device_is_ready(gpio) || !device_is_ready(spi)) {
        LOG_ERR("GPIO or SPI1 not ready");
        return -ENODEV;
    }
    for (size_t i = 0; i < LAMPS_MAX; i++) {
        // reset: input with pull-up, never driven low (the lamps keep running)
        int ret = gpio_pin_configure(gpio, reset_pins[i], GPIO_INPUT | GPIO_PULL_UP);
        if (ret < 0) {
            return ret;
        }
        // chip select: output, inactive (high)
        ret = gpio_pin_configure(gpio, cs_pins[i], GPIO_OUTPUT_HIGH | GPIO_PULL_UP);
        if (ret < 0) {
            return ret;
        }
    }
    LOG_INF("%u lamps", num_lamps);
    return 0;
}

uint8_t lamps_count(void) {
    return num_lamps;
}

int lamp_set_color(uint8_t lamp_index, uint8_t r, uint8_t g, uint8_t b) {
    if (lamp_index >= LAMPS_MAX) {
        return -EINVAL;
    }
    uint8_t request[LAMP_SPI_PACKET_SIZE] = {LAMP_CMD_SET_COLOR};
    put_u16_be(&request[1], color_correct(r, 10));
    put_u16_be(&request[3], color_correct(g, 3));
    put_u16_be(&request[5], color_correct(b, 2));
    uint8_t response[LAMP_SPI_PACKET_SIZE] = {0};
    return lamp_transfer(lamp_index, request, response);
}

int lamps_set_all(uint8_t r, uint8_t g, uint8_t b) {
    int result = 0;
    for (uint8_t i = 0; i < num_lamps; i++) {
        int ret = lamp_set_color(i, r, g, b);
        if (ret < 0) {
            result = ret;
        }
    }
    return result;
}
