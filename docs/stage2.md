# Stage 2 • Link the two ESP32s with eight wires

Question: how fast can an ESP32 really take in eight bits at a time?

One board puts a new value on eight wires at every clock tick. The other stores those wires straight into memory, and the PC checks every value. This is how the ESP32 will read the external converter from stage 6 on.

**Answer so far:** at least 13.33 MHz, with no errors. That is above the 8 MHz this project needs and the 8 MHz Espressif rates it for. 20 MHz did not work, and nothing in between was tried.

## Results

Full run on the two boards, 26 December 2026. The clock and data 0 to 3 went through 47 Ω, data 4 to 7 through 100 Ω.

| Clock | Bad bursts, counting | Bad bursts, random-looking | Clean setups of 4 |
| ---: | ---: | ---: | ---: |
| 1, 2, 4, 5, 6.67 MHz | 0 of 100 each | 0 of 100 each | 4 |
| 8 MHz | 0 of 100 | 0 of 100 | 4 |
| 10 MHz | 0 of 100 | 0 of 100 | 4 |
| 13.33 MHz | 0 of 100 | 0 of 100 | 1 |
| 20 MHz | 100 of 100 | 100 of 100 | 0 |

- **Pass test:** met. At 8 MHz all 200 bursts were perfect, which is 1.6 million values.
- **Margin at 8 MHz:** good. Both clock edges and both memory layouts were clean, and still were at 10 MHz.
- **13.33 MHz is the edge of what works.** Only the rising edge with layout 3 was clean. Layout 3 stores one sample per memory word, so it needs twice the memory.
- **Layout 1 stops working between 10 and 13.33 MHz.** In most failed bursts, almost exactly half the values were wrong, and the error counts fit one value of every pair being replaced by its neighbour. Such a regular fault points to timing inside the chip rather than noise on the wires.
- **GPIO5 rests high** because of a part on one of the boards. It caused no errors.

![Share of perfect bursts at each clock speed](../results/stage2/stage2.png)

Full data: [summary](../results/stage2/stage2.csv), [every burst](../results/stage2/stage2.bursts.csv).

### What 20 MHz shows

The files say "no clock arrived". That wording claims too much. What the receiver saw is that its memory had not filled after 50 ms, when 8,192 values at 20 MHz take about 0.4 ms.

- **It shows** that this pair of boards, sketches and wires does not work at 20 MHz, in any of the four setups.
- **It does not show which part failed.** The sending board may not produce a 20 MHz clock at this setting, the clock may be too weak after the wire and resistor, or the receiver's input may not follow it. Nobody has measured the clock pin.
- **It does not show the exact limit**, which lies somewhere between 13.33 and 20 MHz.

The planned converter runs at 8 MHz, so this does not affect the design.

## Wiring

![Nine signal wires, each with a 33 ohm resistor, and two ground wires between the boards](stage2-wiring.svg)

| Signal | Sending board | Through | Receiving board | Often printed as |
| --- | --- | --- | --- | --- |
| Data 0 | GPIO23 | 33 Ω | GPIO23 | D23, 23 |
| Data 1 | GPIO22 | 33 Ω | GPIO22 | D22, 22 |
| Data 2 | GPIO21 | 33 Ω | GPIO21 | D21, 21 |
| Data 3 | GPIO19 | 33 Ω | GPIO19 | D19, 19 |
| Data 4 | GPIO18 | 33 Ω | GPIO18 | D18, 18 |
| Data 5 | GPIO5 | 33 Ω | GPIO5 | D5, 5 |
| Data 6 | GPIO17 | 33 Ω | GPIO17 | TX2, D17, 17 |
| Data 7 | GPIO16 | 33 Ω | GPIO16 | RX2, D16, 16 |
| Clock | GPIO4 | 33 Ω | GPIO4 | D4, 4 |
| Ground | GND | wire only | GND | GND |
| Ground | second GND | wire only | second GND | GND |

- **Remove the stage 1 wire first**, the one from GPIO25 through 1 kΩ to GPIO34. The ground wire can stay.
- **Leave TX0 and RX0 empty.** They sit between 22 and 21 and carry the USB connection. Do not join 3V3, 5V or VIN between the boards.
- **Resistors go at the sending end.** They calm the ringing on fast edges. Anything from 33 to 220 Ω will do. Plain wires also work for a first try at low speed, but expect errors sooner.
- **Keep wires under about 10 cm** and run one ground wire right beside the clock wire.
- **Check the metal can on the boards.** GPIO16 and GPIO17 are free on ESP32-WROOM modules but [used internally on ESP32-WROVER](https://docs.espressif.com/projects/esp-dev-kits/en/latest/esp32/esp-dev-kits-en-master-esp32.pdf). WROVER boards need two other pins.

## Run it

1. Unplug both boards and remove the stage 1 wire.
2. Plug in the board on COM6, the old generator. In the Arduino IDE open [LinkCounter.ino](../firmware/LinkCounter/LinkCounter.ino), select **ESP32 Dev Module** and COM6, and press **Upload**.
3. Do the same for the board on COM7, the old receiver, with [LinkReceiver.ino](../firmware/LinkReceiver/LinkReceiver.ino).
4. Unplug both boards, add the wires, check them against the picture, then plug both back in. Close Serial Monitor.
5. From the repository root, check the wiring:

   ```sh
   python -m pip install -r requirements.txt
   python desktop/stage2.py --check
   ```

   It drives one wire at a time and names any that is missing, swapped or touching another. A pin can also rest high because of a pull-up resistor or LED on one of the boards. The check then has the sending board pull that wire low at its weakest drive. If the wire follows, it is safe to test. If it stays high, the wire is missing or an end touches 3V3, and the full test does not start.
6. Run the full test, about four minutes:

   ```sh
   python desktop/stage2.py
   ```

Add `--counter COMx --receiver COMy` for other ports. Swapped ports are sorted out automatically. Add `--bursts 5 --out trial` for a quick trial.

To use the oscilloscope again, upload `WaveformGenerator.ino` and `Receiver.ino` and put the stage 1 wire back.

## What it does

At each of 1, 2, 4, 5, 6.67, 8, 10, 13.3 and 20 MHz:

1. Tries both clock edges and two ways of storing samples, five bursts each, and keeps the combination with the fewest errors.
2. Captures 100 bursts of 8,192 values counting 0 to 255.
3. Captures 100 more of random-looking values. These switch many wires at once, as a real converter does, and catch a loss of exactly 256 values, which a count would hide.

A burst is bad if any value is wrong, or if the measured clock is more than 5% off. The clock is timed by the receiving board.

**Pass:** all 100 counting bursts at 8 MHz are perfect. The script also reports the first speed where either pattern fails. Espressif rates this input at [8 MHz](https://docs.espressif.com/projects/esp-faq/en/latest/application-solution/camera-application.html), so errors above that are expected at some point.

It writes `stage2.csv` (one row per speed), `stage2.bursts.csv` (every burst) and `stage2.png` (chart), and refuses to overwrite earlier results.

## Read the result

| What you see | Likely cause |
| --- | --- |
| Most errors on one wire | That wire: loose, long or far from ground |
| Errors spread over all wires at high speed | Clock ringing, or the limit of the chip |
| "Setups clean" drops from 4 to 1 or 2 | Little timing margin left, even if the test still passes |
| Breaks above 0 | Values were missing or repeated, not just misread |
| "Capture never finished" | No usable clock: the clock wire, a sending board that restarted, or a speed that is too high |
| Every burst bad at every speed with good wiring | Probably the code, not the wires |

## How it works

- **Sending:** I2S0 in LCD mode loops over a table in memory. The clock is 40 MHz divided by a whole number. It is inverted so that it rises in the middle of each value. Settings follow Espressif's [parallel LCD driver](https://github.com/espressif/esp-idf/blob/v5.5/components/esp_lcd/i80/esp_lcd_panel_io_i2s.c).
- **Receiving:** I2S0 in camera mode stores the data pins on each clock tick through DMA, without the processor. Settings follow Espressif's [camera driver](https://github.com/espressif/esp32-camera/blob/master/target/esp32/ll_cam.c), with the frame signals held high so that every tick counts.
- **Before a command arrives**, the sending board leaves all nine pins disconnected.

### Burst format

Request: `CAP <count> <layout> <edge>` and a newline. Count is even, up to 8192. Layout 1 packs two samples per memory word, layout 3 one. Edge is 0 for rising, 1 for falling, as set at the input. Reply, little-endian:

| Bytes | Field |
| --- | --- |
| 4 | `LNK1` |
| 2, 2 | Sequence number, problem flags (0 is good) |
| 4 | Sample count |
| 4, 4 | Samples timed, microseconds they took |
| 2, 2 | Layout, edge |
| count | One byte per sample |
| 4 | CRC-32 of everything after `LNK1`, same as Python's `zlib.crc32` |

Flags: 1 capture never finished, 2 memory transfer error, 4 input buffer filled up.

Run `python -m unittest tests.test_stage2 -v` for the checks that need no boards.
