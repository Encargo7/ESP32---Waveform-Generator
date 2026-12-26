# Sine sweep • 10 Hz to 1 kHz

> **Update:** this is the first sweep, taken before the generator fix. Most of the 1 kHz loss came from the generator playing adjacent samples in swapped order. With that corrected the loss is 1.14%. See the [paired sweep](paired-sweep.md).

The measured fundamental stayed within 0.003 dB of its 10 Hz level at every test point through 200 Hz. The first clear drop in this sweep appeared at 500 Hz. By 1 kHz the fundamental had fallen 10.37% (−0.951 dB). No test point reached −3 dB, so this run does not establish the cutoff.

## Setup and measurements

Two classic ESP32 boards shared ground. The generator drove GPIO25 through 1 kΩ to GPIO34 on the receiver. The requested sine was 2.0 Vpp with a 1.65 V offset. The [sweep software](https://github.com/Encargo7/Bench32/blob/f76af36ac8ae8a1dd5851c523c1501ad1ae29943/desktop/scope.py) reported medians of three 0.8 s captures per setting. H1 is the fundamental. Relative level uses 20 log₁₀(H1 / H1 at 10 Hz).

| Set Hz | Read Hz | H1 V RMS | AC V RMS | DC V | dB vs 10 Hz | THD H2–4 (%) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 10.000 | 0.70946 | 0.70956 | 1.64878 | +0.000 | 0.382 |
| 20 | 20.000 | 0.70954 | 0.70959 | 1.64899 | +0.001 | 0.381 |
| 50 | 50.000 | 0.70935 | 0.70938 | 1.64864 | -0.001 | 0.356 |
| 100 | 100.000 | 0.70957 | 0.70958 | 1.64846 | +0.001 | 0.400 |
| 200 | 200.000 | 0.70918 | 0.70922 | 1.64882 | -0.003 | 0.322 |
| 500 | 500.000 | 0.69199 | 0.69202 | 1.64829 | -0.217 | 0.411 |
| 1000 | 1000.000 | 0.63589 | 0.63593 | 1.65121 | -0.951 | 0.503 |

The frequency estimates matched the settings at the displayed precision using the receiver's nominal timebase. The DC readings stayed within 1.71 mV of the requested offset. THD includes only harmonics 2–4 for a consistent comparison. The live FFT can include more harmonics.

## What accounts for the loss?

The [receiver](../firmware/Receiver/Receiver.ino) averages adjacent 20 kS/s conversions before sending 10 kS/s. For a sinusoid, this two-sample average has magnitude |cos(πf/20000)|. Relative to 10 Hz, the predicted losses are 0.027 dB at 500 Hz and 0.108 dB at 1 kHz. That left about 0.84 dB of the 1 kHz loss unexplained at the time.

The later [paired sweep](paired-sweep.md) points to the generator. The classic ESP32 plays each pair of DAC samples in reverse order unless the table compensates for it. When the receiver's average then straddles two swapped pairs, it combines samples three steps apart instead of one, and the magnitude becomes |cos(3πf/20000)|. That predicts 1.003 dB of loss at 1 kHz, close to the 0.951 dB measured here. After the generator was corrected, the measured loss fell to 0.100 dB, close to the 0.108 dB expected from averaging alone.

The test covers the generator, interconnect, receiver and software together. It does not measure each part separately or establish absolute AC accuracy.

## Follow-up

The finer sweep suggested by this run, with a first-conversion diagnostic path and individual captures kept, is done and recorded in the [paired sweep](paired-sweep.md). An independent AC reference at GPIO34 is still needed to separate generator roll-off from receiver response.
