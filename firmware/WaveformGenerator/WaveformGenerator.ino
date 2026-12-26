// Classic ESP32 Dev Module, Arduino-ESP32 4.0.0. Generator only.
// GPIO25 -> 1 kOhm -> receiver GPIO34. Share GND. Power both by USB.
#include <Arduino.h>
#include <driver/dac_continuous.h>
#include <math.h>

#if !CONFIG_IDF_TARGET_ESP32 || !CONFIG_DAC_DMA_AUTO_16BIT_ALIGN
#error "Select classic ESP32 Dev Module with automatic DAC DMA alignment"
#endif

constexpr int RATE_HZ = 20000;
static uint8_t samples[RATE_HZ];
static dac_continuous_handle_t outputHandle;
static int shape = 0, frequencyHz = 20, peakToPeakMv = 2590, offsetMv = 1660;
static bool playing = false;

// Board-specific DC calibration measured at GPIO34 through the 1 kOhm link.
// Previous nominal settings in mV, in order:
// 300, 500, 750, 1200, 1400, 1650, 1900, 2100, 2550, 2700, 2900.
// Codes recover the old firmware's round(setting * 255 / 3300).
// Only the interior points are measurements. The two nominal endpoints
// preserve the full code range outside the measured 317..2800 mV interval.
static constexpr int meterMv[] = {
  0, 317, 512, 743, 1169, 1351, 1630, 1863, 2040, 2470, 2610, 2800, 3300
};
static constexpr int dacCodes[] = {
  0, 23, 39, 58, 93, 108, 128, 147, 162, 197, 209, 224, 255
};
static_assert(sizeof(meterMv) == sizeof(dacCodes), "Calibration table length mismatch");

uint8_t codeForMv(float target) {
  if (target <= 0) return 0;
  if (target >= 3300) return 255;
  size_t hi = 1;
  while (target > meterMv[hi]) ++hi;
  const size_t lo = hi - 1;
  const float fraction = (target - meterMv[lo]) / (meterMv[hi] - meterMv[lo]);
  return lroundf(dacCodes[lo] + fraction * (dacCodes[hi] - dacCodes[lo]));
}

// One second with an integer number of cycles loops without a phase jump.
bool play(int wave, int hz, int pp, int dc) {
  if (wave < 0 || wave > 3 || hz < 5 || hz > 1000 ||
      pp < 0 || pp > 3300 || dc < 0 || dc > 3300 ||
      pp > 2 * dc || pp > 2 * (3300 - dc)) {
    Serial.println("ERR Check frequency and voltage limits");
    return false;
  }
  int phase = 0;
  for (int i = 0; i < RATE_HZ; ++i) {
    const float x = float(phase) / RATE_HZ;
    float v;
    switch (wave) {
      case 0: v = sinf(2.0f * float(PI) * x); break;
      case 1: v = x < 0.5f ? 1.0f : -1.0f; break;
      case 2: v = 1.0f - 4.0f * fabsf(x - 0.5f); break;
      default: v = 2.0f * x - 1.0f; break;
    }
    // Classic ESP32 mono DAC: compensate for adjacent-slot reversal before DMA.
    static_assert(RATE_HZ % 2 == 0, "DAC pair ordering requires an even table");
    samples[i ^ 1] = codeForMv(dc + pp * 0.5f * v);
    phase = (phase + hz) % RATE_HZ;
  }
  // The DMA driver copied the previous table, so it kept playing during calculation.
  if (playing && dac_continuous_stop_cyclically(outputHandle) != ESP_OK) {
    Serial.println("ERR Cannot stop DAC");
    return false;
  }
  playing = false;
  if (dac_continuous_write_cyclically(outputHandle, samples, RATE_HZ, nullptr) != ESP_OK) {
    Serial.println("ERR DAC start failed");
    return false;
  }
  playing = true;
  shape = wave;
  frequencyHz = hz;
  peakToPeakMv = pp;
  offsetMv = dc;
  return true;
}

void reportSettings() {
  if (playing) {
    Serial.printf("GEN1 %d %d %d %d\n", shape, frequencyHz, peakToPeakMv, offsetMv);
  } else {
    Serial.println("ERR DAC idle");
  }
}

void setup() {
  Serial.begin(115200);
  dac_continuous_config_t cfg = {};
  cfg.chan_mask = DAC_CHANNEL_MASK_CH0; // GPIO25
  cfg.freq_hz = RATE_HZ;
  cfg.desc_num = 10;
  cfg.buf_size = 4000; // Two DMA bytes per 8-bit input sample
  cfg.clk_src = DAC_DIGI_CLK_SRC_DEFAULT;
  cfg.chan_mode = DAC_CHANNEL_MODE_SIMUL;
  ESP_ERROR_CHECK(dac_continuous_new_channels(&cfg, &outputHandle));
  ESP_ERROR_CHECK(dac_continuous_enable(outputHandle));
  play(shape, frequencyHz, peakToPeakMv, offsetMv);
}

void loop() {
  static char line[64];
  static size_t used = 0;
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\r') continue;
    if (ch != '\n') {
      if (used < sizeof(line)) line[used++] = ch;
      continue;
    }
    if (used < sizeof(line)) {
      line[used] = 0;
      int wave, hz, pp, dc;
      char extra;
      if (!strcmp(line, "GET")) {
        reportSettings();
      } else if (sscanf(line, "SET %4d %4d %4d %4d %c", &wave, &hz, &pp, &dc, &extra) == 4) {
        if (play(wave, hz, pp, dc)) reportSettings();
      } else {
        Serial.println("ERR Unknown command");
      }
    }
    used = 0;
  }
  delay(2);
}
