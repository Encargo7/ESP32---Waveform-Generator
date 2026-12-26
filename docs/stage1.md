# Stage 1 • Push the built-in converter to its limit

Question: how fast can the ESP32's own converter sample before its readings stop being useful?

**Answer so far:** about 250,000 new readings per second with the driver's default clock, and about 500,000 with that clock doubled, with no extra noise. Memory can be filled at 2 MS/s without losses, but above those limits the converter only repeats readings it already took. The top limit has not been found yet.

## Results

First full run on the two boards, 25 December 2026, with the converter clock at the driver's default:

| Rate set | Rate measured | Lost bursts | 1 kHz error vs 10 kS/s | Noise | New readings per second |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 10 kS/s | 10,000 | 0 of 100 | reference | 1.5 mV | not measurable |
| 100 kS/s | 100,000 | 0 of 100 | −0.34% | 1.6 mV | 97,677 |
| 500 kS/s | 500,000 | 0 of 100 | −0.35% | 1.6 mV | 247,884 |
| 1 MS/s | 1,000,000 | 0 of 100 | −0.35% | 1.6 mV | 249,507 |
| 2 MS/s | 2,000,000 | 0 of 100 | −0.34% | 1.5 mV | 253,228 |

- **Pass test:** met. No losses in 500 bursts, and every rate is within 2%.
- **Speed limit:** the plateau matches a 5 MHz converter clock and 20 clocks per reading, which gives exactly 250,000. The 20 is inferred from this result, not taken from a datasheet.
- **Amplitude:** the −0.35% is close to the −0.41% expected from the generator's own steps, so little of it comes from the converter.
- **Usable range:** a 1 kHz sine still measures correctly at 2 MS/s because it changes slowly. Repeated readings add no detail to fast signals, so treat 250 kS/s as the real limit at the default clock.

![1 kHz error, noise and new readings against sample rate](../results/stage1/stage1.png)

Full data: [summary](../results/stage1/stage1.csv), [every burst](../results/stage1/stage1.bursts.csv), [900 Hz check](../results/stage1/stage1.repeat.csv).

### Doubling the converter clock

Second full run on the same evening, with `--clock-divider 8`. The converter runs at 10 MHz instead of 5 MHz.

| Rate set | Lost bursts | 1 kHz error vs 10 kS/s | Noise | New readings per second |
| ---: | ---: | ---: | ---: | ---: |
| 10 kS/s | 0 of 100 | reference | 1.4 mV | not measurable |
| 100 kS/s | 0 of 100 | −0.62% | 1.4 mV | 98,365 |
| 500 kS/s | 0 of 100 | −0.62% | 1.5 mV | 497,013 |
| 1 MS/s | 0 of 100 | −0.63% | 1.5 mV | 498,314 |
| 2 MS/s | 0 of 100 | −0.63% | 1.5 mV | 505,724 |

- **Speed:** twice the clock gives twice the readings, which supports 20 clocks per reading.
- **Cost:** burst amplitude dropped by about 0.2% at every rate. The live stream, which always uses the default clock, read the same in both runs. That points to the faster clock, not the generator or wiring.
- **The larger error is mostly the reference.** At 10 kS/s a burst sees only every other generator step, so it lands on one of two sets of steps with slightly different amplitudes. The two groups were 0.15% apart in the first run and 0.51% apart in this one, and the script's median happened to fall in the higher group. Against the midpoint of the two groups, every faster rate is −0.40% to −0.41% in both runs, as expected from the generator's steps alone. Why the groups moved further apart is not known.

![1 kHz error, noise and new readings with the converter clock doubled](../results/stage1/stage1-div8.png)

Full data: [summary](../results/stage1/stage1-div8.csv), [every burst](../results/stage1/stage1-div8.bursts.csv), [900 Hz check](../results/stage1/stage1-div8.repeat.csv).

### The odd 900 Hz reading

It is not specific to 900 Hz, and the best explanation is that nothing is broken. The two boards have separate clocks that differ slightly. The generator changes its voltage every 50 µs, and the receiver's sampling moment slowly drifts across those steps. Each time it crosses one, the captured sine jumps by 50 µs.

I simulated a 7 ppm clock difference (one crossing about every 7 seconds) and compared it with the run:

| Capture with a crossing | Simulated | Measured |
| --- | --- | --- |
| 1 kHz live stream | up to 1000.14 Hz, −0.41% | 1000.12 Hz, −0.46% |
| 900 Hz live stream, crossing near the end | 900.008 Hz, −0.05% | 900.007 Hz, −0.06% |
| 900 Hz in the older paired sweep | up to 900.13 Hz, −0.33% | 900.117 Hz, −0.38% |
| 10 kS/s bursts, leftover after the sine fit | 32 to 64 mV, against 2 mV without one | 28 to 63 mV in 7 of 100, against a median of 5 mV |

About 6 affected bursts in 100 would be expected, and there were 7. The clock difference itself has not been measured directly.

One capture does not fit: the first 900 Hz one read 3.4% low, and a crossing explains only about 0.3% of that. The likely cause was the test script. It could mix samples from before the generator changed into the first capture, and in a simulation 0.14 s of the old steady voltage lowers the reading by 3.6%. The script now drops old samples first.

The second run used the corrected script. Ten captures at 900 Hz spread by 0.05%, and ten at 1 kHz by 0.09%, with no low first capture.

## Run it

1. Use the existing loopback with power off while wiring: generator GPIO25 through 1 kΩ to receiver GPIO34, grounds joined, nothing else connected.
2. Flash [Receiver.ino](../firmware/Receiver/Receiver.ino) to the receiver board (ESP32 Dev Module). The generator firmware has not changed.
3. Install the PC packages: `python -m pip install -r requirements.txt`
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
- **New readings per second.** The rate you set is how often memory is filled. If the converter is slower, the same reading is stored again. This column estimates how many readings are really new. Espressif's driver clocks the converter at 80 MHz / 16 = 5 MHz, and a 12-bit conversion needs more than 12 of those clocks, so this was expected to level off somewhere below 400,000 per second. It cannot be estimated at 10 kS/s, where every second reading is skipped.
- **Measured rate.** Timed on the ESP32 with its own clock, to about 0.1% at 2 MS/s.
- **Start retries.** ESP-IDF 6.1.1 sometimes starts the converter without any data arriving ([issue 19628](https://github.com/espressif/esp-idf/issues/19628)). The receiver detects this and tries again, for bursts and for the live stream. Retries are not losses.

If new readings level off, try a faster converter clock as a separate experiment, for example `--clock-divider 4 --out stage1-div4`. A divider of 8 has been [measured](#doubling-the-converter-clock). Settings below 16 are outside the driver's default, so compare noise and amplitude before trusting them.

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

Run `python -m unittest discover -s tests -v` for the desktop checks without any boards.
