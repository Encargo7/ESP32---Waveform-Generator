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

## Before generator calibration

The largest difference from the requested output occurred at 2.70 V. The meter measured 2.61 V at the receiver input, 90 mV below the setting. The scope tracked that input within 1 mV.

## Generator calibration check

The [generator correction](https://github.com/Encargo7/ESP32---Waveform-Generator/commit/fc6edfd532b8fd4593bc9f3b01652ce0e8c9e901) used 11 earlier meter readings. These five additional DC settings were held out of both calibration tables.

| Offset setting (V) | Meter (V) | Scope mean (V) | Scope − meter (mV) | Meter − setting (mV) |
| ---: | ---: | ---: | ---: | ---: |
| 0.60 | 0.597 | 0.596 | -1 | -3 |
| 1.00 | 0.999 | 0.997 | -2 | -1 |
| 1.50 | 1.486 | 1.487 | +1 | -14 |
| 2.00 | 2.010 | 2.007 | -3 | +10 |
| 2.50 | 2.500 | 2.505 | +5 | 0 |

The mean absolute difference between the meter and the requested setting was **5.6 mV**. The largest deviation was 14 mV below the 1.50 V setting. The scope and meter differed by **2.4 mV on average** in absolute terms, with a maximum difference of 5 mV.

The last two meter readings were recorded as 2.01 and 2.5 V. Calculations use the displayed values. The two runs used different settings, so a direct improvement percentage would require a matched retest.

## Limits

These results describe DC readings on this board pair. Comparing the two instruments while connected does not isolate meter loading. That requires observing the same DC setting with the probes disconnected, connected and disconnected again. Meter uncertainty, repeatability, AC amplitude accuracy and bandwidth remain uncharacterized.
