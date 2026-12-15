#ifndef SAMPLE_HAL_GPIO_H
#define SAMPLE_HAL_GPIO_H

#include <stdint.h>
#include "config.h"

typedef struct {
    uint32_t port;
    uint32_t pin;
    uint8_t active_high;
} gpio_pin_t;

void gpio_init(const gpio_pin_t *pin);
void gpio_write(const gpio_pin_t *pin, uint8_t value);
uint32_t gpio_toggle_count(void);

#endif /* SAMPLE_HAL_GPIO_H */
