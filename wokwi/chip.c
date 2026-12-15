#include "wokwi-api.h"
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

typedef struct {
  uart_dev_t uart;
  pin_t en_pin;
  timer_t timer;
  uint32_t tag1_attr;
  uint32_t tag2_attr;
  uint32_t tag3_attr;
  uint32_t distance_attr;
  char tx_buffer[96];
} chip_state_t;

static const char *const epc_table[] = {
  "E2000017221101441890A001",
  "E2000017221101441890A002",
  "E2000017221101441890A003"
};

static void report_reading(void *user_data) {
  chip_state_t *s = (chip_state_t *)user_data;
  const uint32_t distance_cm = attr_read(s->distance_attr);

  if (pin_read(s->en_pin) == LOW || distance_cm > 200) {
    return;
  }

  uint32_t tags[3] = {
    attr_read(s->tag1_attr),
    attr_read(s->tag2_attr),
    attr_read(s->tag3_attr)
  };

  int rssi = -35 - ((int)distance_cm / 5);

  for (int i = 0; i < 3; i++) {
    if (tags[i] == 1) {
      int len = snprintf(s->tx_buffer, sizeof(s->tx_buffer),
                         "TAG,%s,%d\n", epc_table[i], rssi);
      if (len > 0 && (size_t)len < sizeof(s->tx_buffer)) {
        uart_write(s->uart, (uint8_t *)s->tx_buffer, (uint32_t)len);
      }
    }
  }
}

void chip_init(void) {
  chip_state_t *s = (chip_state_t *)malloc(sizeof(chip_state_t));
  if (!s) return;
  memset(s, 0, sizeof(*s));

  s->en_pin = pin_init("EN", INPUT_PULLUP);
  s->tag1_attr = attr_init("tag1", 0);
  s->tag2_attr = attr_init("tag2", 0);
  s->tag3_attr = attr_init("tag3", 0);
  s->distance_attr = attr_init("distanceCm", 250);

  const uart_config_t uart_cfg = {
    .tx = pin_init("TX", INPUT_PULLUP),
    .rx = pin_init("RX", INPUT),
    .baud_rate = 115200,
    .rx_data = NULL,
    .write_done = NULL,
    .user_data = s,
  };
  s->uart = uart_init(&uart_cfg);

  const timer_config_t timer_cfg = {
    .callback = report_reading,
    .user_data = s,
  };
  s->timer = timer_init(&timer_cfg);
  timer_start(s->timer, 800000, true);
}