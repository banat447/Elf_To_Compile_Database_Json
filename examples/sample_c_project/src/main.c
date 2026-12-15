#include <stdint.h>
#include "config.h"
#include "hal/gpio.h"

/* C99 inline + for-loop declaration to verify standard flag handling */
static inline uint32_t scale_ticks(uint32_t count) {
    return count * (uint32_t)(SYSTEM_CLOCK_HZ / 1000000UL);
}

int main(void) {
    const gpio_pin_t led = {
        .port = 1,
        .pin = 13,
        .active_high = 1,
    };

    gpio_init(&led);
    for (uint32_t i = 0; i < 4; ++i) {
        gpio_write(&led, (uint8_t)(i & 1U));
    }

    volatile uint32_t ticks = scale_ticks(gpio_toggle_count());
    return (ticks > 0) ? 0 : 1;
}
