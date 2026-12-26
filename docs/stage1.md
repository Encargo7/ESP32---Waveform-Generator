# Stage 1 • Push the built-in converter to its limit

Question: how fast can the ESP32's own converter sample before its readings stop being useful?

**Status:** the code compiles for Arduino-ESP32 4.0.0 and 3.3.13. The PC side passes tests against simulated boards. Nothing here has been measured on the real boards.

## Run it

1. Use the existing loopback with power off while wiring: generator GPIO25 through 1 kΩ to receiver GPIO34, grounds joined, nothing else connected.
2. Flash [Receiver.ino](../firmware/Receiver/Receiver.ino) to the receiver board (ESP32 Dev Module). The generator firmware has not changed.
3. Install the PC packages: `python -m pip install pyserial numpy pyqtgraph PyQt6 matplotlib`
4. Quick look: run `python desktop/scope.py`, connect SCOPE and GEN, set a 1 kHz sine, open **Burst** and press **Capture**. You should see a clean sine.
5. Close the app, then run the full test from the repository root, with your own ports:

   ```sh
   python desktop/stage1.py --scope COM7 --gen COM6
   ```

Add `--bursts 5 --steady 2 --repeats 2` for a short trial first, with a different `--out` name. Leave the wiring alone during a run.

## What it does

| Step | Signal | Captured |
| --- | --- | --- |
| Amplitude and losses | 1 kHz sine, 2 Vpp, 1.65 V offset | 100 bursts of 4096 samples at each of 10 kS/s, 100 kS/s, 500 kS/s, 1 MS/s and 2 MS/s |
| Noise | Steady 1.65 V | 20 bursts at each rate |
| The odd 900 Hz reading | 900 Hz, then 1 kHz sine | 10 live-stream captures of each, measured like the sine sweep |

It writes `stage1.csv` (one row per rate), `stage1.bursts.csv` (every burst), `stage1.repeat.csv` (900 Hz check) and `stage1.png` (chart). It refuses to overwrite earlier results.

**Pass:** no lost or faulty bursts in 100 at every rate, and a highest rate where the 1 kHz amplitude is within 2% of the 10 kS/s reading. Any answer to the second part is a valid result.

## Read the result

- **1 kHz error.** Expect about −0.4% at 100 kS/s and above even with a perfect converter. The generator's DAC holds each value for 50 µs, and fast bursts see those steps. The 10 kS/s bursts do not.
- **Noise.** Measured on a steady voltage, because on the sine those DAC steps would be counted as noise.
- **New readings per second.** The rate you set is how often memory is filled. If the converter is slower, the same reading is stored again. This column estimates how many readings are really new. Espressif's driver clocks the converter at 80 MHz / 16 = 5 MHz, and a 12-bit conversion needs more than 12 of those clocks, so I expect this to level off somewhere below 400,000 per second. That is a prediction to test. It cannot be estimated at 10 kS/s, where every second reading is skipped.
- **Measured rate.** Timed on the ESP32 with its own clock, to about 0.1% at 2 MS/s.
- **Start retries.** ESP-IDF 6.1.1 sometimes starts the converter without any data arriving ([issue 19628](https://github.com/espressif/esp-idf/issues/19628)). The receiver detects this and tries again, for bursts and for the live stream. Retries are not losses.

If new readings level off, try a faster converter clock as a separate experiment, for example `--clock-divider 4 --out stage1-div4`. Settings below 16 are outside the driver's default, so compare noise and amplitude before trusting them.

## Burst format

Request: `B<rate> <count> <divider>` and a newline. Rate is 10000, or 20000 to 2000000. Count is even, up to 8192. Divider is 0 for the driver's default, or 2 to 16.

Reply, little-endian:

| Bytes | Field |
| --- | --- |
| 4 | `SCB1` |
| 2, 2 | Sequence number, problem flags (0 is good) |
| 4, 4 | Rate requested, sample count |
| 4, 4 | Conversions timed, microseconds they took |
| 2, 2 | Conversions per stored sample, clock divider |
| 2, 2 | Start attempts, longest wait between DMA interrupts in µs |
| 2 × count | 12-bit readings in DMA order |
| 4 | CRC-32 of everything after `SCB1`, same as Python's `zlib.crc32` |

Flags: 1 memory overflow, 2 late interrupt, 4 wrong pin, 8 converter did not start, 16 bad request. Flags 8 and 16 carry no samples.

The ESP32's DMA stores each pair of readings with the later one first. The PC swaps them back, and the test checks that assumption on the 100 kS/s bursts. At 10 kS/s the receiver runs at the driver's 20 kS/s minimum and keeps every second reading. It does not average them as the live stream does, because averaging lowers a 1 kHz sine by 1.2%.

Run `python -m unittest discover -s rev_c -v` for the desktop checks without any boards.
