// Stage 2, capturing board. Classic ESP32 Dev Module, Arduino-ESP32 3.x/4.x.
//
// Reads eight data pins into memory on every tick of an outside clock, using the
// camera mode of I2S0. The hardware moves the samples, so the processor's speed
// does not limit the capture. This is register-level code: Espressif's I2S driver
// does not offer camera mode. Settings follow Espressif's esp32-camera driver.
//
// Commands, 921600 baud, one per line:
//   ID                          which sketch this is
//   PINS                        read the nine pins once, clock in bit 8
//   CAP <count> <layout> <edge> record a burst and send it as one binary frame
#include <Arduino.h>
#include "driver/gpio.h"
#include "esp_private/periph_ctrl.h"
#include "esp_rom_crc.h"
#include "esp_rom_gpio.h"
#include "esp_timer.h"
#include "hal/i2s_ll.h"
#include "soc/gpio_sig_map.h"
#include "soc/i2s_struct.h"
#include "soc/lldesc.h"

#if !CONFIG_IDF_TARGET_ESP32
#error "Choose ESP32 Dev Module (classic ESP32)"
#endif

// D0 to D7, then the clock. Must match LinkCounter.ino and desktop/stage2.py.
constexpr gpio_num_t PINS[] = {
  GPIO_NUM_23, GPIO_NUM_22, GPIO_NUM_21, GPIO_NUM_19, GPIO_NUM_18,
  GPIO_NUM_5, GPIO_NUM_17, GPIO_NUM_16, GPIO_NUM_4
};
constexpr int CLOCK = 8;                 // Index in PINS.
constexpr uint32_t ALWAYS_LOW = 0x30;    // GPIO matrix constants.
constexpr uint32_t ALWAYS_HIGH = 0x38;

constexpr uint32_t MAX_COUNT = 8192;
constexpr uint32_t WARMUP = 64;          // Samples dropped after the start.
constexpr uint32_t TIMEOUT_US = 50000;   // The longest burst takes 8.3 ms at 1 MHz.
constexpr size_t PART_BYTES = 4092;      // Most that one DMA descriptor can hold.
constexpr size_t MAX_BYTES = (MAX_COUNT + WARMUP) * 4;

DMA_ATTR uint32_t memory[MAX_BYTES / 4];
DMA_ATTR uint32_t spill[16];             // Catches samples that arrive after the burst.
DMA_ATTR lldesc_t chain[MAX_BYTES / PART_BYTES + 2];

enum Flag : uint16_t {
  NO_CLOCK = 1,   // The burst never filled. No samples follow.
  DMA_ERROR = 2,  // The DMA reported a descriptor error.
  FIFO_FULL = 4,  // The I2S FIFO filled up during the burst.
};

// Matches HEADER in desktop/stage2.py. Little-endian, then count bytes, then CRC-32.
struct __attribute__((packed)) Header {
  char magic[4];
  uint16_t sequence;
  uint16_t flags;
  uint32_t count;
  uint32_t timedSamples;  // Samples that took timedMicros, for the true clock speed.
  uint32_t timedMicros;
  uint16_t layout;
  uint16_t edge;
};
static_assert(sizeof(Header) == 24, "Header layout must match the PC");

struct __attribute__((packed, aligned(4))) {
  Header header;
  uint8_t samples[MAX_COUNT + 4];  // Room for the CRC after the last sample.
} frame;

void connectPins(bool fallingEdge) {
  for (int i = 0; i < 16; ++i)
    esp_rom_gpio_connect_in_signal(i < CLOCK ? uint32_t(PINS[i]) : ALWAYS_LOW,
                                   I2S0I_DATA_IN0_IDX + i, false);
  esp_rom_gpio_connect_in_signal(PINS[CLOCK], I2S0I_WS_IN_IDX, fallingEdge);
  // Camera frame signals. Held high, so every clock tick stores a sample.
  esp_rom_gpio_connect_in_signal(ALWAYS_HIGH, I2S0I_V_SYNC_IDX, false);
  esp_rom_gpio_connect_in_signal(ALWAYS_HIGH, I2S0I_H_SYNC_IDX, false);
  esp_rom_gpio_connect_in_signal(ALWAYS_HIGH, I2S0I_H_ENABLE_IDX, false);
}

// Memory first, then the spill area, then stop.
void linkMemory(size_t bytes) {
  size_t part = 0;
  for (size_t done = 0; done < bytes; ++part) {
    const size_t size = std::min(PART_BYTES, bytes - done);
    chain[part] = {};
    chain[part].size = size;
    chain[part].owner = 1;
    chain[part].buf = reinterpret_cast<uint8_t*>(memory) + done;
    chain[part].qe.stqe_next = &chain[part + 1];
    done += size;
  }
  chain[part] = {};
  chain[part].size = sizeof(spill);
  chain[part].owner = 1;
  chain[part].buf = reinterpret_cast<uint8_t*>(spill);
}

// Layout 1 stores two samples in each 32-bit word, layout 3 only one.
void capture(uint32_t count, uint32_t layout, uint32_t edge) {
  static portMUX_TYPE lock = portMUX_INITIALIZER_UNLOCKED;
  Header &h = frame.header;
  const uint32_t perWord = layout == 1 ? 2 : 1;
  const uint32_t words = (count + WARMUP) / perWord;

  connectPins(edge);
  linkMemory(words * 4);
  PERIPH_RCC_ATOMIC() {
    i2s_ll_enable_bus_clock(0, true);
    i2s_ll_reset_register(0);
    i2s_ll_enable_core_clock(&I2S0, true);
  }
  i2s_ll_rx_clk_set_src(&I2S0, I2S_CLK_SRC_DEFAULT);  // 160 MHz.
  i2s_ll_set_raw_mclk_div(&I2S0, 2, 1, 0);
  i2s_ll_rx_set_slave_mod(&I2S0, true);
  i2s_ll_rx_enable_right_first(&I2S0, false);
  i2s_ll_rx_enable_msb_right(&I2S0, false);
  i2s_ll_rx_enable_msb_shift(&I2S0, false);
  I2S0.conf.rx_mono = 0;
  I2S0.conf.rx_short_sync = 0;
  i2s_ll_enable_lcd(&I2S0, true);
  i2s_ll_enable_camera(&I2S0, true);
  i2s_ll_enable_dma(&I2S0, true);
  I2S0.fifo_conf.rx_fifo_mod = layout;
  i2s_ll_rx_force_enable_fifo_mod(&I2S0, true);
  I2S0.conf_chan.rx_chan_mod = 1;
  I2S0.sample_rate_conf.rx_bits_mod = 0;
  I2S0.timing.val = 0;
  I2S0.timing.rx_dsync_sw = 1;

  i2s_ll_rx_reset(&I2S0);
  i2s_ll_rx_reset_fifo(&I2S0);
  I2S0.lc_conf.ahbm_fifo_rst = 1;
  I2S0.lc_conf.ahbm_fifo_rst = 0;
  I2S0.lc_conf.ahbm_rst = 1;
  I2S0.lc_conf.ahbm_rst = 0;
  i2s_ll_clear_intr_status(&I2S0, UINT32_MAX);
  I2S0.rx_eof_num = words;

  // The DMA needs no help. Interrupts are off only to time the burst accurately.
  portENTER_CRITICAL(&lock);
  i2s_ll_rx_start_link(&I2S0, uint32_t(chain) & 0xfffff);
  i2s_ll_rx_start(&I2S0);
  const int64_t start = esp_timer_get_time();
  int64_t now = start;
  while (!I2S0.int_raw.in_suc_eof && now - start < TIMEOUT_US) now = esp_timer_get_time();
  const typeof(I2S0.int_raw) status = {.val = I2S0.int_raw.val};
  i2s_ll_rx_stop(&I2S0);
  i2s_ll_rx_stop_link(&I2S0);
  portEXIT_CRITICAL(&lock);

  h.flags = 0;
  if (!status.in_suc_eof) h.flags |= NO_CLOCK;
  if (status.in_dscr_err) h.flags |= DMA_ERROR;
  if (status.rx_wfull) h.flags |= FIFO_FULL;
  h.count = status.in_suc_eof ? count : 0;
  h.timedSamples = count + WARMUP;
  h.timedMicros = now - start;
  h.layout = layout;
  h.edge = edge;

  // The first sample of a word is in bits 16 to 23, the second in bits 0 to 7.
  const uint32_t *word = memory + WARMUP / perWord;
  for (uint32_t i = 0; i < h.count; i += perWord, ++word) {
    frame.samples[i] = *word >> 16;
    if (perWord == 2) frame.samples[i + 1] = *word;
  }
}

void sendFrame() {
  static uint16_t sequence = 0;
  memcpy(frame.header.magic, "LNK1", 4);
  frame.header.sequence = sequence++;
  uint8_t *bytes = reinterpret_cast<uint8_t*>(&frame);
  const size_t length = sizeof(Header) + frame.header.count;
  const uint32_t crc = esp_rom_crc32_le(0, bytes + 4, length - 4);  // Same as zlib.crc32.
  memcpy(bytes + length, &crc, sizeof(crc));
  Serial.write(bytes, length + sizeof(crc));
}

void handle(const char *line) {
  unsigned count = 0, layout = 0, edge = 0;
  char extra;
  if (!strcmp(line, "ID")) {
    Serial.println("LINK receiver 1");
  } else if (!strcmp(line, "PINS")) {
    unsigned levels = 0;
    for (size_t i = 0; i < std::size(PINS); ++i) levels |= gpio_get_level(PINS[i]) << i;
    Serial.printf("OK PINS %u\n", levels);
  } else if (sscanf(line, "CAP %5u %1u %1u %c", &count, &layout, &edge, &extra) == 3 &&
             count >= 2 && count <= MAX_COUNT && count % 2 == 0 &&
             (layout == 1 || layout == 3) && edge <= 1) {
    capture(count, layout, edge);
    sendFrame();
  } else {
    Serial.println("ERR Unknown command");
  }
}

void setup() {
  Serial.begin(921600);
  // Weak pull-downs make an unconnected wire read as low instead of at random.
  gpio_config_t cfg = {};
  for (gpio_num_t pin : PINS) cfg.pin_bit_mask |= 1ULL << pin;
  cfg.mode = GPIO_MODE_INPUT;
  cfg.pull_down_en = GPIO_PULLDOWN_ENABLE;
  ESP_ERROR_CHECK(gpio_config(&cfg));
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
