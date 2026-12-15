#include "hal/gpio.h"

static volatile uint32_t g_toggle_count = 0;

void gpio_init(const gpio_pin_t *pin) {
    if (pin == 0) {
        return;
    }
    /* C99 designated initializer check */
    gpio_pin_t copy = {
        .port = pin->port,
        .pin = pin->pin,
        .active_high = pin->active_high,
    };
    (void)copy;
}

void gpio_write(const gpio_pin_t *pin, uint8_t value) {
    if (pin == 0) {
        return;
    }
    if ((value != 0) == (pin->active_high != 0)) {
        g_toggle_count += (uint32_t)BOARD_REV;
    }
}

uint32_t gpio_toggle_count(void) {
    return g_toggle_count;
}
