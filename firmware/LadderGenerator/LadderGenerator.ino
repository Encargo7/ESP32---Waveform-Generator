// Stage 3, generator board. Classic ESP32 Dev Module, Arduino-ESP32 3.x/4.x.
//
// Plays a wave table on eight pins into the resistor ladder, up to 10 million
// samples per second. I2S0 in LCD mode loops over the table without the processor,
// as in stage 2. Level and offset are set by the two trimmers, not by commands.
//
// Commands, 115200 baud, one per line:
//   SET <shape> <Hz>  0 sine, 1 square, 2 triangle, 3 sawtooth; answers like GET
//   GET               "GEN2 <shape> <Hz> <Hz really played, in millihertz>"
//   HOLD <code>       steady level, 0 to 255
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

// D0 (smallest step) to D7 (largest). Same pins as stage 2.
constexpr gpio_num_t PINS[] = {
  GPIO_NUM_23, GPIO_NUM_22, GPIO_NUM_21, GPIO_NUM_19,
  GPIO_NUM_18, GPIO_NUM_5, GPIO_NUM_17, GPIO_NUM_16
};

constexpr int MIN_HZ = 5;
constexpr int MAX_HZ[] = {500000, 100000, 100000, 100000};  // Per shape.
constexpr uint32_t BASE_HZ = 80000000;  // Sample rate = BASE_HZ / divider.
constexpr uint32_t MIN_DIVIDER = 8;     // 10 MS/s. Stage 2 sent 13.3 without errors.
constexpr uint32_t MAX_SAMPLES = 16384;
constexpr size_t PART_BYTES = 4000;     // A DMA descriptor holds less than 4096 bytes.
constexpr size_t MAX_PARTS = (2 * MAX_SAMPLES + PART_BYTES - 1) / PART_BYTES;

// Two tables, so the old wave keeps playing while the next one is calculated.
DMA_ATTR uint16_t tables[2][MAX_SAMPLES];
DMA_ATTR lldesc_t chain[MAX_PARTS];
int current = 0;

// The table holds `cycles` whole waves in `samples` samples, so it loops cleanly.
struct Plan {
  uint32_t mclk, bck;  // divider = mclk * bck.
  uint32_t samples, cycles;
  double hz;
};

struct { int shape, hz; double played; bool holding; } state;

// Split a divider into the two hardware ones. Returns false if it has no such split.
bool split(uint32_t divider, Plan &plan) {
  for (uint32_t bck = 2; bck <= 63; ++bck) {
    if (divider % bck == 0 && divider / bck >= 2 && divider / bck <= 255) {
      plan.mclk = divider / bck;
      plan.bck = bck;
      return true;
    }
  }
  return false;
}

// Find the sample rate and table length that come closest to the frequency.
Plan makePlan(uint32_t hz) {
  // Slow waves need a slower sample rate, or one cycle would not fit.
  const uint32_t slowest = BASE_HZ / (uint64_t(hz) * MAX_SAMPLES) + 1;
  const uint32_t first = max(MIN_DIVIDER, slowest);
  Plan best = {};
  double bestError = 1;
  for (uint32_t divider = first; divider <= first + 64; ++divider) {
    Plan plan = {};
    if (!split(divider, plan)) continue;
    const double perCycle = double(BASE_HZ) / divider / hz;  // Samples.
    // Above 10 kHz, smoothness matters more than the last few millionths.
    if (divider > first && perCycle < 1000) break;
    const uint32_t most = min(MAX_SAMPLES / perCycle, 1000.0);
    for (uint32_t cycles = most; cycles >= 1 && cycles > most / 2; --cycles) {
      // Even, because the DMA moves samples in pairs.
      const uint32_t samples = 2 * uint32_t(lround(cycles * perCycle / 2));
      if (samples > MAX_SAMPLES) continue;
      const double played = double(BASE_HZ) / divider * cycles / samples;
      const double error = fabs(played / hz - 1);
      if (error < bestError) {
        bestError = error;
        best = plan;
        best.samples = samples;
        best.cycles = cycles;
        best.hz = played;
      }
    }
    if (bestError < 1e-6) break;  // Finer than the crystal, so keep the faster rate.
  }
  return best;
}

// Running total of a square or sawtooth wave up to position p, in cycles of n.
int32_t squareArea(int32_t p, int32_t n) { p %= n; return min(p, n - p); }
float sawArea(int32_t p, int32_t n) { p %= n; return float(int64_t(p) * p) / n - p; }

void fillTable(uint16_t *table, int shape, const Plan &plan) {
  const int32_t n = plan.samples, step = plan.cycles;
  for (int32_t i = 0; i < n; ++i) {
    const int32_t p = int64_t(i) * step % n;  // Phase at the start of this sample.
    const float middle = fmodf((p + 0.5f * step) / n, 1.0f);
    float v;
    switch (shape) {
      case 0: v = sinf(2.0f * float(PI) * middle); break;
      // Jumps rarely fall exactly between two samples. Using the average over the
      // sample puts the edge in the right place once the filter has smoothed it.
      case 1: v = float(squareArea(p + step, n) - squareArea(p, n)) / step; break;
      case 2: v = 1.0f - 4.0f * fabsf(middle - 0.5f); break;
      default: v = (sawArea(p + step, n) - sawArea(p, n)) / step; break;
    }
    table[i ^ 1] = constrain(lroundf(127.5f + 127.5f * v), 0L, 255L);  // I2S sends pairs swapped.
  }
}

void stopClock() {
  i2s_ll_tx_stop(&I2S0);
  i2s_ll_tx_stop_link(&I2S0);
}

// Full drive strength: the pin's own resistance adds to its ladder resistor.
void connectPins(bool toTable) {
  for (size_t i = 0; i < std::size(PINS); ++i) {
    ESP_ERROR_CHECK(gpio_set_direction(PINS[i], GPIO_MODE_OUTPUT));
    ESP_ERROR_CHECK(gpio_set_drive_capability(PINS[i], GPIO_DRIVE_CAP_3));
    // In 16-bit LCD mode the low byte of each value comes out on signals 8 to 15.
    esp_rom_gpio_connect_out_signal(PINS[i], toTable ? I2S0O_DATA_OUT8_IDX + i : SIG_GPIO_OUT_IDX, false, false);
  }
}

// Register settings follow Espressif's own ESP32 parallel LCD driver
// (esp_lcd_panel_io_i2s.c), except that the DMA chain is a closed loop.
void startClock(uint16_t *table, const Plan &plan) {
  stopClock();
  const size_t bytes = 2 * plan.samples;
  const size_t parts = (bytes + PART_BYTES - 1) / PART_BYTES;
  for (size_t i = 0; i < parts; ++i) {
    lldesc_t &part = chain[i];
    part = {};
    part.size = min(PART_BYTES, bytes - i * PART_BYTES);
    part.length = part.size;
    part.owner = 1;
    part.buf = reinterpret_cast<uint8_t*>(table) + i * PART_BYTES;
    part.qe.stqe_next = &chain[(i + 1) % parts];
  }

  PERIPH_RCC_ATOMIC() {
    i2s_ll_enable_bus_clock(0, true);
    i2s_ll_reset_register(0);
    i2s_ll_enable_core_clock(&I2S0, true);
  }
  i2s_ll_tx_clk_set_src(&I2S0, I2S_CLK_SRC_DEFAULT);  // 160 MHz.
  i2s_ll_set_raw_mclk_div(&I2S0, plan.mclk, 1, 0);
  i2s_ll_tx_set_bck_div_num(&I2S0, plan.bck);         // Samples come at half of this.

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
  connectPins(true);

  i2s_ll_tx_start_link(&I2S0, uint32_t(chain) & 0xfffff);
  esp_rom_delay_us(1);  // Let the first values reach the I2S FIFO.
  i2s_ll_tx_start(&I2S0);
}

bool play(int shape, int hz) {
  if (shape < 0 || shape > 3 || hz < MIN_HZ || hz > MAX_HZ[shape]) return false;
  const Plan plan = makePlan(hz);
  const int next = 1 - current;
  fillTable(tables[next], shape, plan);
  startClock(tables[next], plan);
  current = next;
  state = {shape, hz, plan.hz, false};
  return true;
}

void hold(uint8_t code) {
  stopClock();
  for (size_t i = 0; i < std::size(PINS); ++i) gpio_set_level(PINS[i], code >> i & 1);
  connectPins(false);
  state.holding = true;
}

void reportSettings() {
  if (state.holding) {
    Serial.println("ERR Holding a steady level");
  } else {
    Serial.printf("GEN2 %d %d %.0f\n", state.shape, state.hz, state.played * 1000);
  }
}

void handle(const char *line) {
  int a = 0, b = 0;
  char extra;
  if (!strcmp(line, "GET")) {
    reportSettings();
  } else if (sscanf(line, "SET %1d %6d %c", &a, &b, &extra) == 2) {
    if (play(a, b)) {
      reportSettings();
    } else {
      Serial.println("ERR Sine goes from 5 Hz to 500 kHz, the other shapes to 100 kHz");
    }
  } else if (sscanf(line, "HOLD %3d %c", &a, &extra) == 1 && a >= 0 && a <= 255) {
    hold(a);
    Serial.printf("OK HOLD %d\n", a);
  } else {
    Serial.println("ERR Unknown command");
  }
}

void setup() {
  Serial.begin(115200);
  play(0, 1000);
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
