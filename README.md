# Rev C • High-speed ESP32 oscilloscope

This branch starts from the [measured two-ESP32 prototype](https://github.com/Encargo7/ESP32---Waveform-Generator/tree/3e55986d3eb0e5f6ca39703bbbd998ae9b84d172). The existing receiver, generator and desktop app still run the baseline design. The external ADC, capture memory and new analog circuit are proposed experiments. No Rev C hardware has been validated.

## Stage 1 • Burst mode

The receiver can now pause its live stream, fill memory with up to 8192 samples at 10 kS/s to 2 MS/s, and send them as one checked frame. [Run the stage 1 test](docs/stage1.md) to find how fast the built-in converter is still usable. The code has not been run on the boards yet, so there are no results here.

## Generator sample order • bench update

The classic ESP32 generator now reverses adjacent DAC table entries before DMA playback. Each 4000-byte descriptor contains 2000 expanded samples, so the pairs stay within descriptor boundaries. The receiver still averages adjacent ADC readings. Swapping two readings inside that same average would give the same result.

In the [original firmware](https://github.com/Encargo7/Bench32/blob/ac4e724cfd1cdcdc1f8305172c0d8b59df9b2771/firmware/WaveformGenerator/WaveformGenerator.ino), a 1 kHz sine at 2 Vpp and 1.65 V offset produced periodic jumps in the loopback AC RMS display. The jumps stopped during the initial bench check with the generator change. This supports the ordering hypothesis. The clock drift has not been measured directly.

### Paired sweep results

At 1 kHz the averaged fundamental fell **1.14%** relative to 10 Hz after the change (0.70948 to 0.70139 V RMS), compared with **10.31%** before (0.70937 to 0.63620 V RMS). This measures relative loopback response. Absolute accuracy and the individual generator and receiver responses still need independent reference measurements.

The table isolates the averaging effect by subtracting the first-word response from the averaged response after normalizing each to its own 10 Hz median. The largest absolute difference from the model after the change was **0.0079 dB** across the 13 displayed points.

| Hz | Before (dB) | After (dB) | Ideal average (dB) |
| ---: | ---: | ---: | ---: |
| 10 | 0.0000 | 0.0000 | 0.0000 |
| 20 | 0.0002 | -0.0005 | 0.0000 |
| 50 | -0.0007 | 0.0008 | -0.0003 |
| 100 | -0.0082 | -0.0011 | -0.0011 |
| 200 | -0.0012 | -0.0014 | -0.0043 |
| 300 | -0.0090 | -0.0081 | -0.0096 |
| 400 | -0.1424 | -0.0158 | -0.0171 |
| 500 | -0.2362 | -0.0281 | -0.0268 |
| 600 | -0.0329 | -0.0343 | -0.0386 |
| 700 | -0.0496 | -0.0499 | -0.0526 |
| 800 | -0.5960 | -0.0655 | -0.0688 |
| 900 | -0.7626 | -0.0819 | -0.0871 |
| 1000 | -0.9535 | -0.0997 | -0.1076 |

### Repeatability across 39 captures

The corrected sweep (`fixed-run-01.csv` and `fixed-run-01.captures.csv`) contains three captures at each of 13 frequencies. Median frequency and both fundamental RMS medians match the summary at its displayed precision for every tone.

At 1 kHz the spread between the highest and lowest averaged fundamental readings fell from **65.108 mV to 0.033 mV**. The largest spread after correction was **2.670 mV at 900 Hz** (0.38% of the median). The third capture at 900 Hz read 900.117 Hz and both amplitude readings dipped together. Repeat 900 Hz and 1 kHz with unchanged wiring to check whether that dip recurs. Three captures per tone do not establish long-term stability.

## Run the paired ADC experiment

**Implemented on this branch.** Start with the existing two classic ESP32 boards. This test needs no external ADC or new PCB. It measures how much the receiver's adjacent-sample averaging changes sine amplitude.

1. Use the existing low-voltage loopback only. With power off, connect generator GPIO25 through 1 kΩ to receiver GPIO34 and join grounds. Disconnect other signal sources. Use the current [generator](firmware/WaveformGenerator/WaveformGenerator.ino) and [receiver](firmware/Receiver/Receiver.ino) on their respective boards. The GeneratorPairTest sketch already includes the same ordering change.
2. Close serial monitors. From the repository root run `python -m pip install pyserial numpy pyqtgraph PyQt6`, then `python desktop/scope.py`. Connect SCOPE and GEN to their respective ports and wait for live data.
3. Open **Sine sweep**, check **Compare ADC pairs**, and select **Start sweep**. Leave both boards connected for about 36 seconds. The sweep requests a 2 Vpp sine at 1.65 V offset and restores the previous generator settings on completion. If restoration fails, check the output manually.
4. Choose **Save CSV** with a fresh filename, for example `pairs.csv`. The summary has 13 frequencies. The companion `pairs.captures.csv` stores 39 individual measurement results, three per tone. Keep both. An interrupted run can save completed tones only.
5. Run `python rev_c/compare_sweep.py pairs.csv` to compare the averaged path with the original seven points. To isolate the averaging effect within this run, inspect **Avg − first dB** against **Model dB** in the summary.

### How to read the result

Each 0.8 s capture yields two 10 kS/s traces from identical pairs of 20 kS/s readings. The average path rounds in ADC counts before voltage calibration. The diagnostic path takes the first word of each DMA pair. Its order in physical time is unverified. Skipping averaging changes aliasing, so use this comparison only with a known sine. The live trace continues to show the average.

The app takes the median H1 amplitude of three captures per path and normalizes each path to its own 10 Hz median. An ideal two-point average predicts about −0.108 dB at 1 kHz relative to the first-word path. If the measured difference agrees, the remaining loopback loss needs an independent measurement at GPIO34. Compare the three repeats before interpreting small differences. This comparison cannot determine absolute accuracy or isolate the generator response by itself.

### Compatibility and tests

Normal mode uses the existing SCP1 stream. A single ASCII P requests SCP2 for three seconds, renewed once per second during diagnostics. N ends the lease. SCP2 contains a little-endian 16-bit sequence number, 256 little-endian 12-bit readings in 16-bit words, then the existing CRC over sequence and data. The viewer clears sample history on format changes and sequence gaps. Legacy receivers continue to support the normal sweep.

Run `python -m unittest discover -s rev_c -v` for synthetic desktop checks without serial devices. Hardware timing, analog response and sustained USB throughput still require a bench run.

## Reproduce the baseline

The [receiver](firmware/Receiver/Receiver.ino) feeds [the desktop app](desktop/scope.py) at 10 kS/s. The [generator](firmware/WaveformGenerator/WaveformGenerator.ino) runs on a second board. The [loopback sweep](docs/sine-sweep.md) measured −0.951 dB at 1 kHz relative to 10 Hz. This includes the generator, receiver and processing. The sweep never reached −3 dB.

Repeat the sweep with the same 2 Vpp sine, 1.65 V offset and wiring. Save the desktop CSV and run the following from the repository root with Python 3.

```sh
python3 rev_c/compare_sweep.py esp32-sweep.csv
```

Each curve uses its own 10 Hz reference. A positive change at 1 kHz means the new response is higher relative to 10 Hz. Check the raw voltages separately for absolute gain errors. The tool uses the seven shared test frequencies and ignores additional points.

## Build and test in stages

1. **Verify the analog response.** The paired sweep above accounts for most of the observed change at 1 kHz. Check GPIO34 with a reference scope so generator roll-off can be separated from receiver error.
2. **Prove digital capture first.** Feed a known counter pattern into an 8-bit FIFO. Start at a low write clock and check for missing, repeated or reordered bytes after each burst. Record overflow flags. Stop writes before reading for the first prototype.
3. **Add the external ADC.** Target one 8-bit channel at 20 MS/s, then try 32 MS/s. Choose the ADC, clock and FIFO together after checking voltage levels, clock edges, setup and hold times, and ESP32 pin availability. At one byte per sample, 32 KiB stores 1.6384 ms at 20 MS/s or 1.024 ms at 32 MS/s. Measure dead time between bursts.
4. **Validate the analog input.** Design input protection, scaling, bias and an anti-alias filter for the selected ADC. Sweep with a calibrated lab source to test the 2–5 MHz bandwidth goal. Measure the −3 dB point and clipping separately. Keep the original generator for low-frequency comparisons.
5. **Adapt the viewer.** Keep the existing SCP1 decoder. Give burst captures a separate frame format carrying sample rate, count, calibration, trigger index, sequence number and overflow status. Verify time and voltage axes with known signals before comparing traces.

## Isolate CPU performance

Replay the same captured buffer at 80, 160 and 240 MHz on a compatible classic ESP32. Keep sample clock, buffer size, peripheral clock and workload fixed. Time FIFO readout, triggering, FFT and serial transfer separately. Record median and worst-case times, dropped frames and checksum failures. Only investigate above-rated clocks as a separate experiment after establishing stable results. A faster FFT alone does not establish a faster ADC sample rate.
