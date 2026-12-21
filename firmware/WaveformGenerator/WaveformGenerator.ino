/*
 * Two-board ESP32 sine wave test | Arduino IDE, ESP32 Dev Module
 *
 * Upload with GENERATOR_MODE set to 1 on the generator, then set it
 * to 0 and upload to the receiver using its own serial port.
 *
 * With USB disconnected, wire generator GPIO25 through 1 kOhm to
 * receiver GPIO34 and connect GND to GND. Power each board by USB.
 * Open Serial Plotter on the receiver at 115200 baud.
 * Use only the generator output for this unprotected input.
 */

#define GENERATOR_MODE 1

#if GENERATOR_MODE == 1

constexpr int DAC_PIN = 25;
constexpr int SAMPLES = 100;
constexpr int TARGET_HZ = 100;
constexpr int STEP_US = 1000000 / (TARGET_HZ * SAMPLES);
uint8_t sineWave[SAMPLES];

void setup() {
  for (int i = 0; i < SAMPLES; ++i) {
    sineWave[i] = static_cast<uint8_t>(128 + 100 * sin(2 * PI * i / SAMPLES));
  }
}

void loop() {
  for (int i = 0; i < SAMPLES; ++i) {
    dacWrite(DAC_PIN, sineWave[i]);
    // DAC writes add overhead, so the actual frequency will be lower.
    delayMicroseconds(STEP_US);
  }
}

#elif GENERATOR_MODE == 0

constexpr int ADC_PIN = 34;
constexpr int SAMPLE_DELAY_US = 1000;  // Try 200 for more detail per cycle.

void setup() {
  Serial.begin(115200);
  analogReadResolution(12);
}

void loop() {
  // Raw 12-bit counts. ADC and serial overhead also affect sample timing.
  Serial.println(analogRead(ADC_PIN));
  delayMicroseconds(SAMPLE_DELAY_US);
}

#else
#error "Set GENERATOR_MODE to 1 (generator) or 0 (receiver)"
#endif
