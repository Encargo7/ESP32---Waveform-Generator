# Rev C • High-speed ESP32 oscilloscope

This branch starts from the [measured two-ESP32 prototype](https://github.com/Encargo7/ESP32---Waveform-Generator/tree/3e55986d3eb0e5f6ca39703bbbd998ae9b84d172). The existing receiver, generator and desktop app still run the baseline design. The external ADC, capture memory and new analog circuit are proposed experiments. No Rev C hardware has been validated.

## Reproduce the baseline

The [receiver](firmware/Receiver/Receiver.ino) feeds [the desktop app](desktop/scope.py) at 10 kS/s. The [generator](firmware/WaveformGenerator/WaveformGenerator.ino) runs on a second board. The [loopback sweep](docs/sine-sweep.md) measured −0.951 dB at 1 kHz relative to 10 Hz. This includes the generator, receiver and processing. The sweep never reached −3 dB.

Repeat the sweep with the same 2 Vpp sine, 1.65 V offset and wiring. Save the desktop CSV and run the following from the repository root with Python 3.

```sh
python3 rev_c/compare_sweep.py esp32-sweep.csv
```

Each curve uses its own 10 Hz reference. A positive change at 1 kHz means the new response is higher relative to 10 Hz. Check the raw voltages separately for absolute gain errors. The tool uses the seven shared test frequencies and ignores additional points.

## Build and test in stages

1. **Isolate the existing loss.** Repeat the paired-sample averaging test proposed in the sweep report. Check GPIO34 with a reference scope so generator roll-off can be separated from receiver error.
2. **Prove digital capture first.** Feed a known counter pattern into an 8-bit FIFO. Start at a low write clock and check for missing, repeated or reordered bytes after each burst. Record overflow flags. Stop writes before reading for the first prototype.
3. **Add the external ADC.** Target one 8-bit channel at 20 MS/s, then try 32 MS/s. Choose the ADC, clock and FIFO together after checking voltage levels, clock edges, setup and hold times, and ESP32 pin availability. At one byte per sample, 32 KiB stores 1.6384 ms at 20 MS/s or 1.024 ms at 32 MS/s. Measure dead time between bursts.
4. **Validate the analog input.** Design input protection, scaling, bias and an anti-alias filter for the selected ADC. Sweep with a calibrated lab source to test the 2–5 MHz bandwidth goal. Measure the −3 dB point and clipping separately. Keep the original generator for low-frequency comparisons.
5. **Adapt the viewer.** Keep the existing SCP1 decoder. Give burst captures a separate frame format carrying sample rate, count, calibration, trigger index, sequence number and overflow status. Verify time and voltage axes with known signals before comparing traces.

## Isolate CPU performance

Replay the same captured buffer at 80, 160 and 240 MHz on a compatible classic ESP32. Keep sample clock, buffer size, peripheral clock and workload fixed. Time FIFO readout, triggering, FFT and serial transfer separately. Record median and worst-case times, dropped frames and checksum failures. Only investigate above-rated clocks as a separate experiment after establishing stable results. A faster FFT alone does not establish a faster ADC sample rate.
