// Stage 2, sending board. Classic ESP32 Dev Module, Arduino-ESP32 3.x/4.x.
//
// Puts a new 8-bit value on eight pins at up to 20 MHz, with a clock on a ninth.
// I2S0 in LCD mode sends the values from memory in an endless loop, so the
// processor cannot disturb the timing. Pins stay disconnected until a command.
//
// Commands, 921600 baud, one per line:
//   ID                      which sketch this is
//   RUN <divider> <pattern> clock at 40 MHz / divider; pattern 0 counts, 1 is noise
//   SET <mask>              drive the marked pins high and release the rest
//   LOW <mask>              pull the marked pins low, gently, and release the rest
//   STOP                    release every pin
#include <Arduino.h>
#include "driver/gpio.h"
#include "esp_private/periph_ctrl.h"
#include "esp_rom_gpio.h"
#include "esp_rom_sys.h"
#include "hal/i2s_ll.h"
#include "soc/gpio_sig_map.h"
#include "soc/i2s_struct.h"
#include "soc/lldesc.h"

#if !CONFIG_IDF_TARGET_ESP32
#error "Choose ESP32 Dev Module (classic ESP32)"
#endif

// D0 to D7, then the clock. Must match LinkReceiver.ino and desktop/stage2.py.
constexpr gpio_num_t PINS[] = {
  GPIO_NUM_23, GPIO_NUM_22, GPIO_NUM_21, GPIO_NUM_19, GPIO_NUM_18,
  GPIO_NUM_5, GPIO_NUM_17, GPIO_NUM_16, GPIO_NUM_4
};
constexpr int CLOCK = 8;  // Index in PINS.

constexpr size_t VALUES = 4096;  // One pass of the loop: 16 counts of 256.
constexpr size_t PARTS = 4;      // A DMA descriptor holds less than 4096 bytes.
DMA_ATTR uint16_t values[VALUES];
DMA_ATTR lldesc_t chain[PARTS];

// Same sequence as stage2.pattern() on the PC.
void fillValues(bool noise) {
  uint16_t state = 0xACE1;
  for (size_t i = 0; i < VALUES; ++i) {
    uint8_t value = i;
    if (noise) {
      for (int step = 0; step < 8; ++step) state = (state >> 1) ^ ((state & 1) ? 0xB400 : 0);
      value = state;
    }
    values[i ^ 1] = value;  // I2S sends the upper half of each 32-bit word first.
  }
}

void stopClock() {
  i2s_ll_tx_stop(&I2S0);
  i2s_ll_tx_stop_link(&I2S0);
}

// Pins marked in the mask go high or low. The others are inputs with a weak
// pull-down, so two shorted wires never have one board pin pushing against another.
// Low uses the weakest drive: enough to beat a pull-up resistor or an LED, while
// keeping the current small if the wire is really in 3V3.
void setPins(uint32_t mask, bool high = true) {
  for (size_t i = 0; i < std::size(PINS); ++i) {
    const bool driven = mask >> i & 1;
    gpio_config_t cfg = {};
    cfg.pin_bit_mask = 1ULL << PINS[i];
    cfg.mode = driven ? GPIO_MODE_OUTPUT : GPIO_MODE_INPUT;
    cfg.pull_down_en = driven ? GPIO_PULLDOWN_DISABLE : GPIO_PULLDOWN_ENABLE;
    gpio_set_level(PINS[i], high);
    gpio_set_drive_capability(PINS[i], driven && !high ? GPIO_DRIVE_CAP_0 : GPIO_DRIVE_CAP_DEFAULT);
    ESP_ERROR_CHECK(gpio_config(&cfg));
    if (driven) esp_rom_gpio_connect_out_signal(PINS[i], SIG_GPIO_OUT_IDX, false, false);
  }
}

// Register settings follow Espressif's own ESP32 parallel LCD driver
// (esp_lcd_panel_io_i2s.c), except that the DMA chain is a closed loop.
void startClock(uint32_t divider, bool noise) {
  stopClock();
  setPins(0);
  fillValues(noise);
  for (size_t i = 0; i < PARTS; ++i) {
    lldesc_t &part = chain[i];
    part = {};
    part.size = sizeof(values) / PARTS;
    part.length = sizeof(values) / PARTS;
    part.owner = 1;
    part.buf = reinterpret_cast<uint8_t*>(values) + i * part.size;
    part.qe.stqe_next = &chain[(i + 1) % PARTS];
  }

  PERIPH_RCC_ATOMIC() {
    i2s_ll_enable_bus_clock(0, true);
    i2s_ll_reset_register(0);
    i2s_ll_enable_core_clock(&I2S0, true);
  }
  i2s_ll_tx_clk_set_src(&I2S0, I2S_CLK_SRC_DEFAULT);  // 160 MHz.
  i2s_ll_set_raw_mclk_div(&I2S0, 2, 1, 0);
  i2s_ll_tx_set_bck_div_num(&I2S0, divider);          // The pin clock is half of this.

  i2s_ll_tx_reset(&I2S0);
  i2s_ll_tx_reset_dma(&I2S0);
  i2s_ll_tx_reset_fifo(&I2S0);
  i2s_ll_dma_enable_eof_on_fifo_empty(&I2S0, true);
  i2s_ll_dma_enable_owner_check(&I2S0, false);        // The loop reuses its descriptors.
  i2s_ll_dma_enable_auto_write_back(&I2S0, false);
  i2s_ll_enable_dma(&I2S0, true);
  i2s_ll_enable_lcd(&I2S0, true);
  i2s_ll_tx_stop_on_fifo_empty(&I2S0, true);
  i2s_ll_tx_set_slave_mod(&I2S0, false);
  i2s_ll_tx_set_bits_mod(&I2S0, 16);
  i2s_ll_tx_select_std_slot(&I2S0, I2S_STD_SLOT_BOTH, true);
  i2s_ll_tx_enable_right_first(&I2S0, true);

  // In 16-bit LCD mode the low byte of each value comes out on signals 8 to 15.
  for (int i = 0; i < CLOCK; ++i) {
    ESP_ERROR_CHECK(gpio_set_direction(PINS[i], GPIO_MODE_OUTPUT));
    esp_rom_gpio_connect_out_signal(PINS[i], I2S0O_DATA_OUT8_IDX + i, false, false);
  }
  // Inverted, so the clock rises in the middle of each value.
  ESP_ERROR_CHECK(gpio_set_direction(PINS[CLOCK], GPIO_MODE_OUTPUT));
  esp_rom_gpio_connect_out_signal(PINS[CLOCK], I2S0O_WS_OUT_IDX, true, false);

  i2s_ll_tx_start_link(&I2S0, uint32_t(chain) & 0xfffff);
  esp_rom_delay_us(1);  // Let the first values reach the I2S FIFO.
  i2s_ll_tx_start(&I2S0);
}

void handle(const char *line) {
  unsigned a = 0, b = 0;
  char extra;
  if (!strcmp(line, "ID")) {
    Serial.println("LINK counter 2");
  } else if (sscanf(line, "RUN %2u %1u %c", &a, &b, &extra) == 2 && a >= 2 && a <= 40 && b <= 1) {
    startClock(a, b);
    Serial.printf("OK RUN %u %u\n", a, b);
  } else if (sscanf(line, "SET %3u %c", &a, &extra) == 1 && a < 1u << std::size(PINS)) {
    stopClock();
    setPins(a);
    Serial.printf("OK SET %u\n", a);
  } else if (sscanf(line, "LOW %3u %c", &a, &extra) == 1 && a < 1u << std::size(PINS)) {
    stopClock();
    setPins(a, false);
    Serial.printf("OK LOW %u\n", a);
  } else if (!strcmp(line, "STOP")) {
    stopClock();
    setPins(0);
    Serial.println("OK STOP");
  } else {
    Serial.println("ERR Unknown command");
  }
}

void setup() {
  Serial.begin(921600);
  PERIPH_RCC_ATOMIC() {
    i2s_ll_enable_bus_clock(0, true);
    i2s_ll_reset_register(0);
  }
  setPins(0);
}

void loop() {
  static char line[32];
  static size_t used = 0;
  while (Serial.available()) {
    const char ch = Serial.read();
    if (ch == '\r') continue;
    if (ch != '\n') {
      if (used < sizeof(line)) line[used++] = ch;
      continue;
    }
    if (used < sizeof(line)) {
      line[used] = 0;
      handle(line);
    }
    used = 0;
  }
  delay(1);
}
