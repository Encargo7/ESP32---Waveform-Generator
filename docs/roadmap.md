# Roadmap

Build a one-channel oscilloscope with a matching waveform generator, where an ESP32 does the capturing and the circuits around it are designed, soldered and tested by hand. The first full version targets 8 MS/s and 1.5 MHz of bandwidth.

All speeds and pass figures below are design targets until a stage records its result.

## Rules

- **Chips are fine, finished instruments are not.** ESP32 dev boards, single chips and bare circuit boards are in. Ready-made converter boards, scope kits and front-end modules are out.
- **The ESP32 does the capture.** No second microcontroller or memory chip takes over the hard part, so each limit is a real ESP32 limit.
- **Every stage ends in a measurement.** The next stage starts when the pass test is met, and the result goes in this repository.

## Target design

```mermaid
flowchart LR
  P[Probe] --> F[Protected input<br>ranges, buffer, 1.5 MHz filter] --> A[AD9280 converter<br>8 bits, 8 MS/s] -->|8 data lines| E[ESP32<br>capture and trigger] --> D[PC app, then<br>built-in screen]
  G[Generator ESP32] -->|8 pins| L[Resistor ladder] --> O[Filter and<br>output amplifier]
```

### ESP32 limits behind it

| Limit | Published figure | What the design does |
| --- | --- | --- |
| Built-in converter speed | [2 MS/s](https://documentation.espressif.com/esp32_datasheet_en.pdf), Wi-Fi off | Stage 1 finds how much is usable |
| Parallel input, classic ESP32 | [8 MHz](https://docs.espressif.com/projects/esp-faq/en/latest/application-solution/camera-application.html) | Sets the 8 MS/s target |
| Parallel input, ESP32-S3 | [40 MHz](https://docs.espressif.com/projects/esp-faq/en/latest/application-solution/camera-application.html) | Allows 32 MS/s in stage 9 |
| Internal memory | [520 KB in total](https://documentation.espressif.com/esp32_datasheet_en.pdf), shared with the program | Short bursts, not endless recording |

The earlier Rev C plan aimed for 20 to 32 MS/s with a separate memory chip. This roadmap drops that chip and moves the higher speed to the ESP32-S3 stage.

**Why 1.5 MHz.** At 8 MS/s, a 6.5 MHz signal shows up falsely as 1.5 MHz. A 4th-order Butterworth filter set to 1.5 MHz cuts it by about 51 dB, which is below the AD9280's noise floor of about 49 dB down. That still leaves just over five samples per cycle at 1.5 MHz.

## Stages

### 1. Push the built-in converter to its limit

*How good is the converter already on the chip?*

- Add a burst mode to the receiver: fill memory, stop, then send it to the PC.
- Give bursts their own format with sample rate, count and checksum.
- Record a 1 kHz sine at 10 kS/s, 100 kS/s, 500 kS/s, 1 MS/s and 2 MS/s, and plot noise and amplitude error.
- Repeat the odd 900 Hz reading from the [paired sweep](paired-sweep.md).

**Pass:** 100 bursts of 4,096 samples with no losses, and a chart showing the highest rate where the 1 kHz amplitude stays within 2% of the 10 kS/s reading.

### 2. Link the two ESP32s with eight wires

*How fast can it really take in parallel data?* This is the riskiest stage, so it comes before buying a converter.

Wiring, steps and code: [stage 2 guide](stage2.md).

- Program board 2 to count from 0 to 255 on eight pins, with a clock on a ninth.
- Capture those pins straight into memory on board 1, using camera mode on I2S0. Espressif's [standard I2S driver](https://docs.espressif.com/projects/esp-idf/en/v6.1/esp32/api-reference/peripherals/i2s.html) does not cover this, so it is register-level code.
- Start at 1 MHz, step up to 8 MHz, then go past it until errors appear.
- Keep wires under about 10 cm, with a ground wire beside the clock and 33 Ω in series with each line.

**Pass:** 100 bursts of 8,192 counts at 8 MHz with no missing, repeated or swapped values. Record the first speed that fails.

**If it fails:** use the fastest clean speed and scale the filter to match. At 4 MS/s the bandwidth becomes 0.75 MHz.

### 3. Build a faster waveform generator

*How clean a signal can eight digital pins make?*

Parts, wiring, steps and code: [stage 3 guide](stage3.md).

- Build an 8-bit R-2R resistor ladder from 0.1% resistors, or 1% ones sorted with a meter.
- Drive it with the stage 2 parallel output, playing a wave table instead of a count.
- Add a smoothing filter and an output amplifier with level control, offset control and a 50 Ω output.
- Add the new frequency range to the PC app.

**Pass:** all four shapes from 10 Hz to 100 kHz, and sine to 500 kHz. The ladder's 256 steps all rise in order when checked slowly.

### 4. Build a converter from comparators

*Can the ESP32 read a converter made from scratch?*

- Create seven voltage levels with a chain of eight equal resistors.
- Compare the input with each level using seven comparators from two LM339 chips.
- Feed the outputs into the stage 2 capture pins, pulled up to 3.3 V, and count the ones in software.

This gives a 3-bit scope with eight levels. The LM339 takes [about 1.3 µs to respond](https://ti.com/product/lm339a), so run it near 100 kS/s.

**Pass:** a 1 kHz sine shows all eight levels in order, and each switching point is within 5% of its calculated voltage.

### 5. Build the input circuit

*The analogue design that makes it a real instrument.*

- Build a 1 MΩ input with ±1, ±5 and ±20 V ranges and AC or DC coupling.
- Add clamps so an overload cannot reach the electronics behind it.
- Add an OPA354 buffer on a ±2.5 V supply, then an offset stage that centres the signal for the converter.
- Trim the divider's small capacitors until a square wave has flat tops.
- Build the 1.5 MHz filter and sweep it with the stage 3 generator as far as 500 kHz.
- Try it on a breadboard at low frequency, then rebuild it soldered with short leads.

**Pass:** input resistance within 2% of 1 MΩ, gain within 2% on each range, and 24 V on the ±1 V range never pushes the output outside 0 to 3.3 V. Do the overload test before connecting the converter or ESP32.

### 6. Design and solder the converter board

*The first custom circuit board.*

- Practise on a cheap adapter board with the same 0.65 mm pin spacing.
- Draw the AD9280 board in KiCad: solid ground layer, capacitors tight against the supply pins, short data lines.
- Bring clock, data and power out on a header that fits both a classic ESP32 and an ESP32-S3.
- Order bare boards, solder them by hand and check for shorts before applying power.
- Start the clock slow, then step up to the speed proven in stage 2.

**Pass:** at 8 MS/s, a clean 100 kHz sine from a lab generator gives at least 7 effective bits.

### 7. Make it a fast oscilloscope

*Can the ESP32 capture, find the trigger and send data without missing a beat?*

- Join the input circuit, converter board and capture code.
- Capture continuously into a ring of memory, so the signal before the trigger is visible.
- Add rising and falling edge triggers, plus auto, normal and single modes.
- Add time per division, volts per division, and calibration stored on the ESP32.
- Split the work across both processor cores, and time each job at 80, 160 and 240 MHz with the same captured data.

**Pass:** steady traces from 100 Hz to 1 MHz, a measured −3 dB point between 1.35 and 1.65 MHz, and DC readings within 2% of a multimeter. The bandwidth test needs a calibrated lab generator.

### 8. Turn it into a standalone instrument

- Add a small SPI colour screen, with knobs and buttons on an I2C expander chip to save pins.
- Combine input circuit, power supply and converter on one second-version board, with the ESP32 plugged in.
- Build a case with BNC sockets, a 1 kHz probe test point and a label stating the maximum input.
- Write a one-page specification using only measured numbers.

**Pass:** it finds and shows an unknown signal with no PC attached, and still meets the stage 7 figures inside the case.

### 9. Go faster with an ESP32-S3 (optional)

*How much more does the newer chip give?*

- Plug the same converter board into an ESP32-S3 and repeat the stage 2 test up to 32 MHz.
- Rebuild the filter for 6 MHz.
- Compare both chips: speed, errors, noise and screens per second.

**Pass:** error-free capture at 32 MS/s, the AD9280's top speed, and a measured bandwidth near 6 MHz.

## Parts

Buy one stage at a time, after the stage before it passes.

| Stage | Parts |
| ---: | --- |
| 1 | Nothing new, only the two ESP32 boards |
| 2 | Breadboard, short wires, 33 Ω resistors |
| 3 | Matched or 0.1% ladder resistors, op amps, filter parts |
| 4 | Two LM339 chips, eight equal resistors, pull-ups |
| 5 | OPA354 op amps with SOT-23 adapters, clamp diodes, trimmer capacitors, inductors, BNC sockets, ±2.5 V supply parts |
| 6 | Two AD9280ARSZ converters (one spare), bare circuit boards, practice adapter |
| 8 | SPI screen, knobs, I2C expander, case |
| 9 | ESP32-S3 dev board |

Tools: a multimeter, a fine-tipped soldering iron, flux, solder wick and magnification. From stage 6, also a few hours with a calibrated generator and scope.

## Safety

**Never connect this scope to mains or to anything powered directly from it.** The probe's ground clip joins the PC's ground through USB. Keep to battery or isolated low-voltage circuits, 20 V at most once the stage 5 input is built and tested. Until then, the input takes 0 to 3.3 V only.
