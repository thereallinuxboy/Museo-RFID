// Simulatore del lettore UHF FM-506 per Wokwi.
//
// Ogni 800 ms, se il pin EN e' alto e la distanza e' <= 200 cm, invia via UART
// una riga per ogni biglietto presente:  TAG,<EPC>,<RSSI>\n
// Gli EPC devono coincidere con visitors[] in sketch.ino.

#include "wokwi-api.h"
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

#define NUM_TAG 3
#define PERIODO_US 800000
#define DISTANZA_MAX_CM 200

static const char *const epc_table[NUM_TAG] = {
  "E2000017221101441890A001",
  "E2000017221101441890A002",
  "E2000017221101441890A003"
};

typedef struct {
  uart_dev_t uart;
  pin_t en_pin;
  timer_t timer;
  uint32_t tag_attr[NUM_TAG];
  uint32_t distance_attr;
  bool busy;  // true finche' la UART sta trasmettendo tx_buffer
  // Tutte le righe di un ciclo in un unico buffer: uart_write fallisce se la
  // trasmissione precedente non e' finita, quindi si scrive una sola volta.
  char tx_buffer[NUM_TAG * 40];
} chip_state_t;

static void on_write_done(void *user_data) {
  chip_state_t *s = (chip_state_t *)user_data;
  s->busy = false;
}

static void report_reading(void *user_data) {
  chip_state_t *s = (chip_state_t *)user_data;
  const uint32_t distance_cm = attr_read(s->distance_attr);

  if (s->busy || pin_read(s->en_pin) == LOW || distance_cm > DISTANZA_MAX_CM) {
    return;
  }

  // Piu' lontano = segnale piu' debole, con un piccolo rumore di +/-2 dBm
  const int rssi_base = -35 - ((int)distance_cm / 5);

  size_t len = 0;
  for (int i = 0; i < NUM_TAG; i++) {
    if (attr_read(s->tag_attr[i]) != 1) continue;
    const int rssi = rssi_base + (rand() % 5) - 2;
    const int n = snprintf(s->tx_buffer + len, sizeof(s->tx_buffer) - len,
                           "TAG,%s,%d\n", epc_table[i], rssi);
    if (n < 0 || (size_t)n >= sizeof(s->tx_buffer) - len) break;
    len += (size_t)n;
  }

  if (len > 0 && uart_write(s->uart, (uint8_t *)s->tx_buffer, (uint32_t)len)) {
    s->busy = true;
  }
}

void chip_init(void) {
  chip_state_t *s = (chip_state_t *)calloc(1, sizeof(chip_state_t));
  if (!s) return;

  s->en_pin = pin_init("EN", INPUT_PULLUP);
  s->tag_attr[0] = attr_init("tag1", 0);
  s->tag_attr[1] = attr_init("tag2", 0);
  s->tag_attr[2] = attr_init("tag3", 0);
  s->distance_attr = attr_init("distanceCm", 250);

  const uart_config_t uart_cfg = {
    .tx = pin_init("TX", INPUT_PULLUP),
    .rx = pin_init("RX", INPUT),
    .baud_rate = 115200,
    .rx_data = NULL,
    .write_done = on_write_done,
    .user_data = s,
  };
  s->uart = uart_init(&uart_cfg);

  const timer_config_t timer_cfg = {
    .callback = report_reading,
    .user_data = s,
  };
  s->timer = timer_init(&timer_cfg);
  timer_start(s->timer, PERIODO_US, true);
}
