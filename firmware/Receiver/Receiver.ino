// Receiver only. Classic ESP32 Dev Module, Arduino-ESP32 3.x/4.x.
// GPIO34 = ADC1 channel 6. Use the existing shared ground and 1 kOhm link.
#include <Arduino.h>
#include "esp_adc/adc_continuous.h"
#include "esp_idf_version.h"

#if !CONFIG_IDF_TARGET_ESP32
#error "Choose ESP32 Dev Module (classic ESP32)"
#endif

constexpr size_t BLOCK = 128;
static_assert(SOC_ADC_DIGI_RESULT_BYTES == 2, "Expected 16-bit ADC records");
adc_continuous_handle_t adcHandle = nullptr;
alignas(4) uint16_t rawSamples[2 * BLOCK];
uint16_t frameNumber = 0;

// CRC-16/CCITT-FALSE; matches Python binascii.crc_hqx(payload, 0xffff).
uint16_t frameCRC(const uint8_t *data, size_t length) {
  uint16_t crc = 0xffff;
  while (length--) {
    crc ^= uint16_t(*data++) << 8;
    for (int i = 0; i < 8; ++i)
      crc = (crc << 1) ^ ((crc & 0x8000) ? 0x1021 : 0);
  }
  return crc;
}

void setup() {
  Serial.begin(921600);
  adc_continuous_handle_cfg_t pool = {};
  pool.max_store_buf_size = 8192;
  pool.conv_frame_size = sizeof(rawSamples);
  ESP_ERROR_CHECK(adc_continuous_new_handle(&pool, &adcHandle));

  static adc_digi_pattern_config_t pin = {};
  pin.atten = ADC_ATTEN_DB_12;
  pin.channel = ADC_CHANNEL_6;
  pin.unit = ADC_UNIT_1;
  pin.bit_width = 12;
  adc_continuous_config_t cfg = {};
  cfg.pattern_num = 1;
  cfg.adc_pattern = &pin;
  cfg.sample_freq_hz = 20000;
  cfg.conv_mode = ADC_CONV_SINGLE_UNIT_1;
#if ESP_IDF_VERSION_MAJOR < 6
  cfg.format = ADC_DIGI_OUTPUT_FORMAT_TYPE1;
#endif
  ESP_ERROR_CHECK(adc_continuous_config(adcHandle, &cfg));
  ESP_ERROR_CHECK(adc_continuous_start(adcHandle));
}

void loop() {
  uint32_t bytes = 0;
  esp_err_t result = adc_continuous_read(adcHandle, reinterpret_cast<uint8_t*>(rawSamples),
                                         sizeof(rawSamples), &bytes, 100);
  if (result != ESP_OK || bytes != sizeof(rawSamples)) {
    ++frameNumber;  // Signal a discontinuity to the viewer.
    return;
  }

  // A short lease returns to the legacy stream if the viewer disconnects.
  static bool pairs = false;
  static uint32_t requested = 0;
  while (Serial.available()) {
    int cmd = Serial.read();
    if (cmd == 'P') {
      pairs = true;
      requested = millis();
    } else if (cmd == 'N') {
      pairs = false;
    }
  }
  if (uint32_t(millis() - requested) >= 3000) pairs = false;

  // SCP1 = 128 rounded averages. SCP2 = 128 pairs in DMA buffer order.
  uint16_t frame[2 * BLOCK + 4];
  frame[0] = 0x4353;
  frame[1] = pairs ? 0x3250 : 0x3150;
  frame[2] = frameNumber++;
  const size_t count = pairs ? 2 * BLOCK : BLOCK;
  for (size_t i = 0; i < BLOCK; ++i) {
    const uint16_t a = rawSamples[2*i] & 0xfff;
    const uint16_t b = rawSamples[2*i + 1] & 0xfff;
    if (pairs) {
      frame[3+2*i] = a;
      frame[4+2*i] = b;
    } else {
      frame[3+i] = (a + b + 1) / 2;
    }
  }
  frame[count+3] = frameCRC(reinterpret_cast<uint8_t*>(&frame[2]), 2*(count+1));
  Serial.write(reinterpret_cast<uint8_t*>(frame), 2*(count+4));
}
