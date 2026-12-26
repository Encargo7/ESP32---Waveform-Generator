// Receiver only. Classic ESP32 Dev Module, Arduino-ESP32 3.x/4.x.
// GPIO34 = ADC1 channel 6. Use the existing shared ground and 1 kOhm link.
//
// Streams 10 kS/s continuously. "B<rate> <count> <divider>\n" pauses the stream,
// fills memory with one burst at up to 2 MS/s, sends it and resumes the stream.
#include <Arduino.h>
#include "esp_adc/adc_continuous.h"
#include "esp_idf_version.h"
#include "esp_rom_crc.h"
#include "esp_timer.h"
#include "hal/adc_ll.h"

#if !CONFIG_IDF_TARGET_ESP32
#error "Choose ESP32 Dev Module (classic ESP32)"
#endif

constexpr size_t BLOCK = 128;
static_assert(SOC_ADC_DIGI_RESULT_BYTES == 2, "Expected 16-bit ADC records");
adc_continuous_handle_t adcHandle = nullptr;
alignas(4) uint16_t rawSamples[2 * BLOCK];
uint16_t frameNumber = 0;

constexpr uint32_t STREAM_HZ = 20000;    // Two conversions per 10 kS/s sample.
constexpr uint32_t MAX_BURST = 8192;     // Samples in one burst.
constexpr uint32_t FRAME_CONV = 512;     // Conversions per DMA interrupt in a burst.
constexpr uint32_t FRAME_BYTES = FRAME_CONV * SOC_ADC_DIGI_RESULT_BYTES;
constexpr uint32_t WARMUP_FRAMES = 2;    // Dropped while the converter settles.
constexpr uint32_t DMA_FRAMES = 5;       // INTERNAL_BUF_NUM in Espressif's driver.
constexpr int START_ATTEMPTS = 10;

enum BurstFlag : uint16_t {
  POOL_OVERFLOW = 1,   // Memory filled before the burst was read out.
  LATE_INTERRUPT = 2,  // DMA may have lapped the interrupt, so samples may be lost.
  WRONG_CHANNEL = 4,   // A sample was not tagged as GPIO34.
  NO_DATA = 8,         // The converter never started. No samples follow.
  BAD_REQUEST = 16,    // Unsupported rate, count or divider. No samples follow.
};

// Matches desktop/burst.py. Little-endian, then count samples, then CRC-32.
struct __attribute__((packed)) BurstHeader {
  char magic[4];
  uint16_t sequence;
  uint16_t flags;
  uint32_t rateHz;            // Requested sample rate.
  uint32_t count;
  uint32_t timedConversions;  // Conversions that took timedMicros, for the true rate.
  uint32_t timedMicros;
  uint16_t keep;              // Conversions per stored sample.
  uint16_t clockDivider;      // 80 MHz / divider clocks the converter. 0 = driver default.
  uint16_t starts;            // Start attempts needed.
  uint16_t longestGapMicros;  // Longest wait between DMA interrupts.
};
static_assert(sizeof(BurstHeader) == 32, "Header layout must match the PC");

struct __attribute__((packed, aligned(4))) {
  BurstHeader header;
  uint16_t samples[MAX_BURST + 2];  // Room for the CRC after the last sample.
} burst;

// Written by the ADC interrupt, read after the burst is complete.
struct {
  volatile uint32_t frames;
  volatile uint32_t wanted;
  volatile bool overflow;
  volatile uint32_t longestGap;
  volatile int64_t first, last;
} timing;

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

bool onFrame(adc_continuous_handle_t, const adc_continuous_evt_data_t *, void *) {
  const uint32_t frame = timing.frames + 1;
  if (frame > timing.wanted) return false;
  const int64_t now = esp_timer_get_time();
  if (frame == WARMUP_FRAMES) timing.first = now;
  if (frame > WARMUP_FRAMES) {
    const uint32_t gap = now - timing.last;
    if (gap > timing.longestGap) timing.longestGap = gap;
  }
  timing.last = now;
  timing.frames = frame;
  return false;
}

bool onOverflow(adc_continuous_handle_t, const adc_continuous_evt_data_t *, void *) {
  // Overflow after the last wanted frame is harmless.
  if (timing.frames < timing.wanted) timing.overflow = true;
  return false;
}

// Create and configure the ADC driver. The caller starts it.
esp_err_t openAdc(uint32_t conversionHz, uint32_t poolBytes, uint32_t frameBytes) {
  adc_continuous_handle_cfg_t pool = {};
  pool.max_store_buf_size = poolBytes;
  pool.conv_frame_size = frameBytes;
  esp_err_t result = adc_continuous_new_handle(&pool, &adcHandle);
  if (result != ESP_OK) {
    adcHandle = nullptr;
    return result;
  }

  static adc_digi_pattern_config_t pin = {};
  pin.atten = ADC_ATTEN_DB_12;
  pin.channel = ADC_CHANNEL_6;
  pin.unit = ADC_UNIT_1;
  pin.bit_width = 12;
  adc_continuous_config_t cfg = {};
  cfg.pattern_num = 1;
  cfg.adc_pattern = &pin;
  cfg.sample_freq_hz = conversionHz;
  cfg.conv_mode = ADC_CONV_SINGLE_UNIT_1;
#if ESP_IDF_VERSION_MAJOR < 6
  cfg.format = ADC_DIGI_OUTPUT_FORMAT_TYPE1;
#endif
  return adc_continuous_config(adcHandle, &cfg);
}

void startStream() {
  ESP_ERROR_CHECK(openAdc(STREAM_HZ, 8192, sizeof(rawSamples)));
  ESP_ERROR_CHECK(adc_continuous_start(adcHandle));
}

void closeAdc() {
  ESP_ERROR_CHECK(adc_continuous_deinit(adcHandle));
  adcHandle = nullptr;
}

void stopStream() {
  // Stopping twice would log text into the binary stream, so stop only here.
  ESP_ERROR_CHECK(adc_continuous_stop(adcHandle));
  closeAdc();
}

// Read conversions into burst.samples. Returns false if the converter stalls.
bool fillBurst(uint32_t skip, uint32_t keep, uint32_t count) {
  alignas(4) static uint16_t chunk[FRAME_CONV];
  uint32_t seen = 0, stored = 0;
  while (stored < count) {
    uint32_t bytes = 0;
    // The slowest frame takes 25.6 ms, so 100 ms of silence means a stall.
    if (adc_continuous_read(adcHandle, reinterpret_cast<uint8_t*>(chunk),
                            sizeof(chunk), &bytes, 100) != ESP_OK) return false;
    for (uint32_t i = 0; i < bytes / 2 && stored < count; ++i, ++seen) {
      if (seen < skip || (seen - skip) % keep) continue;
      if (chunk[i] >> 12 != ADC_CHANNEL_6) burst.header.flags |= WRONG_CHANNEL;
      burst.samples[stored++] = chunk[i] & 0xfff;
    }
  }
  return true;
}

void captureBurst(uint32_t rateHz, uint32_t count, uint32_t divider) {
  BurstHeader &h = burst.header;
  // The driver's minimum is 20 kS/s. Below that, keep every second conversion.
  // Skipping, unlike the stream's averaging, does not reduce the amplitude.
  const uint32_t keep = rateHz < STREAM_HZ ? 2 : 1;
  const uint32_t conversionHz = rateHz * keep;
  const uint32_t frames = (count * keep + FRAME_CONV - 1) / FRAME_CONV;

  h.flags = 0;
  h.timedConversions = frames * FRAME_CONV;
  h.timedMicros = 0;
  h.starts = 0;
  h.longestGapMicros = 0;

  // The pool holds the whole burst, so serial and loop timing cannot lose samples.
  bool filled = false;
  if (openAdc(conversionHz, (WARMUP_FRAMES + frames + 2) * FRAME_BYTES, FRAME_BYTES) == ESP_OK) {
    adc_continuous_evt_cbs_t callbacks = {};
    callbacks.on_conv_done = onFrame;
    callbacks.on_pool_ovf = onOverflow;
    ESP_ERROR_CHECK(adc_continuous_register_event_callbacks(adcHandle, &callbacks, nullptr));
    // ESP-IDF 6.1.1 sometimes starts without converting (esp-idf issue 19628).
    while (!filled && h.starts < START_ATTEMPTS) {
      ++h.starts;
      h.flags = 0;
      timing.frames = 0;
      timing.wanted = WARMUP_FRAMES + frames;
      timing.overflow = false;
      timing.longestGap = 0;
      if (adc_continuous_start(adcHandle) != ESP_OK) break;
      // Start restores the default divider of 16, so override it afterwards.
      if (divider) adc_ll_digi_set_clk_div(divider);
      filled = fillBurst(WARMUP_FRAMES * FRAME_CONV, keep, count);
      adc_continuous_stop(adcHandle);
      adc_continuous_flush_pool(adcHandle);
    }
  }
  if (adcHandle) closeAdc();

  if (filled) {
    const uint32_t gap = timing.longestGap;
    h.timedMicros = timing.last - timing.first;
    h.longestGapMicros = gap < UINT16_MAX ? gap : UINT16_MAX;
    if (timing.overflow) h.flags |= POOL_OVERFLOW;
    if (uint64_t(gap) * conversionHz >=
        uint64_t(DMA_FRAMES - 1) * FRAME_CONV * 1000000) h.flags |= LATE_INTERRUPT;
  } else {
    h.flags = NO_DATA;
    count = 0;
  }
  h.rateHz = rateHz;
  h.count = count;
  h.keep = keep;
  h.clockDivider = divider;
}

void sendBurst() {
  static uint16_t sequence = 0;
  memcpy(burst.header.magic, "SCB1", 4);
  burst.header.sequence = sequence++;
  uint8_t *bytes = reinterpret_cast<uint8_t*>(&burst);
  const size_t length = sizeof(BurstHeader) + 2 * burst.header.count;
  const uint32_t crc = esp_rom_crc32_le(0, bytes + 4, length - 4);  // Same as zlib.crc32.
  memcpy(bytes + length, &crc, sizeof(crc));
  Serial.write(bytes, length + sizeof(crc));
}

void runBurst(const char *request) {
  unsigned rate = 0, count = 0, divider = 0;
  char extra;
  const int fields = sscanf(request, "%7u %5u %3u %c", &rate, &count, &divider, &extra);
  const bool valid = fields >= 2 && fields <= 3 &&
                     (rate == STREAM_HZ / 2 || (rate >= STREAM_HZ && rate <= 2000000)) &&
                     count >= 2 && count <= MAX_BURST && count % 2 == 0 &&
                     (divider == 0 || (divider >= 2 && divider <= 16));
  if (valid) {
    stopStream();
    captureBurst(rate, count, divider);
    startStream();
    ++frameNumber;  // The stream paused, so mark a discontinuity.
  } else {
    burst.header = {};
    burst.header.flags = BAD_REQUEST;
  }
  sendBurst();
}

void setup() {
  Serial.begin(921600);
  startStream();
}

// True while the viewer wants SCP2 pairs. A short lease returns to the legacy
// stream if the viewer disconnects.
bool readCommands() {
  static bool pairs = false;
  static uint32_t requested = 0;
  static char request[32];
  static size_t used = 0;
  static bool reading = false;
  while (Serial.available()) {
    const int cmd = Serial.read();
    if (reading) {
      if (cmd != '\n' && used < sizeof(request) - 1) {
        request[used++] = cmd;
        continue;
      }
      reading = false;
      request[used] = 0;
      runBurst(request);
    } else if (cmd == 'B') {
      reading = true;
      used = 0;
    } else if (cmd == 'P') {
      pairs = true;
      requested = millis();
    } else if (cmd == 'N') {
      pairs = false;
    }
  }
  if (uint32_t(millis() - requested) >= 3000) pairs = false;
  return pairs;
}

void loop() {
  // Read commands first so a stalled converter cannot block them.
  const bool pairs = readCommands();
  uint32_t bytes = 0;
  esp_err_t result = adc_continuous_read(adcHandle, reinterpret_cast<uint8_t*>(rawSamples),
                                         sizeof(rawSamples), &bytes, 100);
  if (result != ESP_OK || bytes != sizeof(rawSamples)) {
    ++frameNumber;  // Signal a discontinuity to the viewer.
    if (result == ESP_ERR_TIMEOUT) {
      // The converter can fail to start (esp-idf issue 19628). Try again.
      stopStream();
      startStream();
    }
    return;
  }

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
