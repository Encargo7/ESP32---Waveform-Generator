# Bench32

An oscilloscope and waveform generator built by hand around the ESP32.

The project has two goals: find out what an ESP32 can really do, and finish with a working instrument. The ESP32 does the capturing, and the circuits around it are designed, soldered and tested from individual chips. No ready-made converter boards, scope kits or front-end modules.

**Target for the first full version:** one channel, 8 million samples per second (MS/s) and 1.5 MHz of bandwidth. That is 800 times the live sample rate today. It is a design target, not a result.

## Where it stands

| Part | Working today | Target |
| --- | --- | --- |
| Scope | 10 kS/s live, one channel, built-in converter on GPIO34 | 8 MS/s bursts from an external converter |
| Input | 0 to 3.3 V only, straight to the pin, **no protection** | 1 MΩ, protected, ±1, ±5 and ±20 V ranges |
| Generator | Sine, square, triangle and sawtooth, 5 Hz to 1 kHz | The same shapes to 100 kHz, sine to 500 kHz |
| Display | PC app with trigger, FFT, measurements and sine sweep | Its own screen and knobs, no PC needed |

Measured so far on this pair of boards:

- **DC accuracy:** scope readings within 5 mV of a multimeter at nine settings. [DC validation](docs/dc-validation.md)
- **Loopback response:** 1.14% amplitude loss at 1 kHz relative to 10 Hz, over 39 captures. [Paired sweep](docs/paired-sweep.md)
- **Parallel input:** one board read eight wires from the other at up to 13.33 MHz without errors. 20 MHz failed. [Stage 2](docs/stage2.md)

## Roadmap

Every stage ends in a measurement, and the next one starts only when that test passes. Details and pass tests are in the [full roadmap](docs/roadmap.md).

| Stage | Build | Status |
| ---: | --- | --- |
| 1 | [Push the built-in converter to its limit](docs/stage1.md) | Passed: about 250,000 new readings per second, or 500,000 with a faster converter clock |
| 2 | [Link the two ESP32s with eight wires](docs/stage2.md) | Passed: no errors at 8 MHz, or at any tested speed up to 13.33 MHz |
| 3 | [Faster waveform generator from a resistor ladder](docs/stage3.md) | Designed and coded, not built yet |
| 4 | Homemade converter from comparators | Not started |
| 5 | Protected input circuit | Not started |
| 6 | Converter board, designed and soldered | Not started |
| 7 | Fast oscilloscope | Not started |
| 8 | Standalone instrument | Not started |
| 9 | Optional: go faster with an ESP32-S3 | Not started |

## Try the working version

You need two classic ESP32 Dev Modules, a 1 kΩ resistor and a PC.

1. With power off, connect generator **GPIO25** through **1 kΩ** to receiver **GPIO34**, and join the grounds. Connect nothing else.
2. In the Arduino IDE, select **ESP32 Dev Module** and flash [WaveformGenerator.ino](firmware/WaveformGenerator/WaveformGenerator.ino) to one board and [Receiver.ino](firmware/Receiver/Receiver.ino) to the other. The generator is written for Arduino-ESP32 4.0.0.
3. Close Serial Monitor, then run the app from the repository root:

   ```sh
   python -m pip install -r requirements.txt
   python desktop/scope.py
   ```

4. Enter the receiver port under SCOPE and the generator port under GEN, and connect both.

The voltage calibration belongs to this pair of boards. Other boards need their own.

> [!WARNING]
> Keep the input between 0 and 3.3 V. Never connect this project to mains or to anything powered directly from it. The ground wire joins your PC's ground through USB, so a wrong connection can destroy the PC or injure you.

## Repository

| Path | Contents |
| --- | --- |
| [firmware/](firmware) | Receiver and generator sketches, the two stage 2 sketches, and the stage 3 ladder generator |
| [desktop/](desktop) | PC scope app and the stage 1, 2 and 3 tests |
| [tools/](tools) | Sweep comparison script |
| [tests/](tests) | Desktop checks that need no boards |
| [docs/](docs) | Roadmap and bench results |
| [results/](results) | Raw data from bench runs |

Run the checks with `python -m unittest discover -s tests -v`.
