# DC voltage validation

The scope mean was **1–2 mV below the multimeter** at four DC settings held out of the seven-point calibration. The mean absolute difference was 1.25 mV using the recorded values.

## Bench setup

The generator drove GPIO34 on the receiver from GPIO25 through 1 kΩ with a shared ground. With amplitude set to 0 Vpp, the multimeter measured DC voltage from GPIO34 to receiver ground. Each scope reading is the displayed mean of the latest 2,000 samples, about 200 ms at the nominal 10 kS/s rate.

[Scope software used for this test](../desktop/scope.py) · Calibration revision [6fd5587](https://github.com/Encargo7/ESP32---Waveform-Generator/commit/6fd5587f3f183bace9166e823ac9f0bff5ccb1c3)

| Offset setting (V) | Meter (V) | Scope mean (V) | Scope − meter (mV) | Meter − setting (mV) |
| ---: | ---: | ---: | ---: | ---: |
| 0.50 | 0.512 | 0.510 | -2 | +12 |
| 1.40 | 1.351 | 1.350 | -1 | -49 |
| 1.90 | 1.863 | 1.862 | -1 | -37 |
| 2.70 | 2.610 | 2.609 | -1 | -90 |

The spreadsheet displayed 0.51 and 2.61. Trailing zeros above align the columns. The differences assume those entries had no additional hidden digits.

## Interpretation

The largest difference from the requested output occurred at 2.70 V. The meter measured 2.61 V at the receiver input, 90 mV below the setting. The scope tracked that input within 1 mV. This makes the generator output the next place to investigate.

These comparisons cover DC means on this board pair. Meter uncertainty, repeatability, AC amplitude accuracy and bandwidth remain uncharacterized. The four readings alone do not establish a ±2 mV accuracy specification.
