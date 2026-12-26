# Stage 3 • Build a faster waveform generator

Question: how clean a signal can eight digital pins make?

The generator board puts a new 8-bit number on eight pins up to 10 million times per second. A ladder of equal resistors turns each number into a voltage. Two op amp chips then smooth it and set its size and position.

**Status:** designed, simulated and coded. Not built or measured yet.

**Target:** all four shapes from 10 Hz to 100 kHz, sine to 500 kHz, and all 256 ladder steps rising in order.

## Parts

| Part | Used | Buy | Example |
| --- | ---: | ---: | --- |
| 10 kΩ resistor, **0.1%** | 25 | 30 | Yageo MFP-25BRD52-10K |
| Dual op amp, 8-pin DIP | 2 | 3 | Microchip MCP6022-I/P |
| 1 kΩ trimmer, 3 pins in a row (LEVEL) | 1 | 1 | Bourns 3296W-1-102LF |
| 10 kΩ trimmer, 3 pins in a row (OFFSET) | 1 | 1 | Bourns 3296W-1-103LF |
| 2.2 kΩ, 3.3 kΩ and 4.7 kΩ resistors, 1% | 2 each | 10 each | Yageo MFR-25FBF52 series |
| 47 Ω and 1 kΩ resistors | 1 each | from earlier stages | |
| 22 pF, 47 pF and 100 pF capacitors, C0G | 1 each | 3 each | |
| 100 nF ceramic capacitor | 3 | 10 | |
| 10 µF electrolytic capacitor | 2 | 3 | |
| Breadboard with 830 points, jumper wires | 1, about 27 | | |

**Do not swap the 10 kΩ resistors for ordinary 1% ones** without sorting them on a multimeter. In 3,000 simulated ladders, every one made from 0.1% resistors rose at all 256 steps. About 1 in 6 made from random 1% resistors did not.

## Circuit

![Circuit diagram: resistor ladder, smoothing filter, level and offset control, output](stage3-schematic.svg)

| Block | What it does |
| --- | --- |
| Ladder | Each pin adds half as much voltage as the next one. A 5 kΩ part is two 10 kΩ resistors side by side, so all ladder parts match. |
| IC1A | Amplifies the ladder signal and removes the sharpest edges |
| IC1B | 1 MHz low-pass filter that smooths the steps |
| IC2B | Makes a steady 1.65 V, called MID, as the middle of the signal |
| IC2A | Output amplifier. LEVEL sets the size and OFFSET moves the whole signal up or down. |

**Safe for the receiver.** Both chips run from the ESP32's 3.3 V, so the output cannot leave 0 to 3.3 V whatever the trimmers do.

**The output has about 50 Ω of resistance**, but do not connect a 50 Ω load. The signal sits around 1.65 V, so such a load would draw more current than the chip gives cleanly.

## Build it

![Breadboard with every part and wire](stage3-breadboard.svg)

Letters are rows and numbers are columns, as printed on the breadboard. Most breadboards have the same layout, but check yours. Keep the USB cables unplugged whenever you move a part.

### 1. Upload the code

1. In the Arduino IDE, open [LadderGenerator.ino](../firmware/LadderGenerator/LadderGenerator.ino), select **ESP32 Dev Module** and COM6, and press **Upload**.
2. Do the same with [Receiver.ino](../firmware/Receiver/Receiver.ino) and COM7. Stage 2 replaced it on that board.
3. Unplug both boards and remove all stage 2 wires.

### 2. Build the ladder

1. Put eight 10 kΩ resistors across the middle gap, from row e to row g, in columns 3, 8, 13, 18, 23, 28, 33 and 38.
2. Put 10 kΩ resistors in pairs along the lower half:

   | Rows | Columns |
   | --- | --- |
   | a and b | 3 to 8, 13 to 18, 23 to 28, 33 to 38 |
   | c and d | 8 to 13, 18 to 23, 28 to 33 |

3. Put one 10 kΩ resistor from d3 to the bottom − rail.
4. Join the top − rail and the bottom − rail with a wire.
5. Connect the generator board:

   | Pin | GPIO23 | GPIO22 | GPIO21 | GPIO19 | GPIO18 | GPIO5 | GPIO17 | GPIO16 |
   | --- | --- | --- | --- | --- | --- | --- | --- | --- |
   | Hole | j3 | j8 | j13 | j18 | j23 | j28 | j33 | j38 |

6. Connect the generator's **GND** to the top − rail. Leave 3V3 for later.

### 3. Check the ladder with a multimeter

1. Plug in the generator board only, close Serial Monitor, and run from the repository root:

   ```sh
   python -m pip install -r requirements.txt
   python desktop/stage3.py --ladder
   ```

2. Put the black probe on a − rail and the red probe on column 38, for example c38. Follow the script. It turns on one pin at a time and names any that is wrong.

Go on only when it says the ladder is right, then unplug the board.

### 4. Add the rest

1. Push in the chips across the middle gap with the **notch to the left**. IC1 has pin 1 in e44, and IC2 has pin 1 in e56.
2. Add the trimmers: LEVEL (1 kΩ) in c51, c52 and c53, and OFFSET (10 kΩ) in h61, h62 and h63.
3. Add the resistors and capacitors:

   | Part | From | To |
   | --- | --- | --- |
   | 3.3 kΩ | c44 | c45 |
   | 22 pF | b44 | b45 |
   | 2.2 kΩ | a44 | a48 |
   | 2.2 kΩ | g47 | g48 |
   | 100 pF | h46 | h48 |
   | 47 pF | j47 | top − rail |
   | 100 nF | i44 | top − rail |
   | 3.3 kΩ | a52 | a57 |
   | 4.7 kΩ | c56 | c57 |
   | 4.7 kΩ | d57 | d62 |
   | 47 Ω | b56 | b60 |
   | 1 kΩ | c60 | c63 |
   | 100 nF | i56 | top − rail |
   | 10 kΩ | g59 | top + rail |
   | 10 kΩ | h59 | top − rail |
   | 10 µF | i59 (long leg) | top − rail |
   | 100 nF | f62 | f63 |
   | 10 µF | top + rail (long leg) | top − rail |

4. Add the wires:

   | From | To | | From | To |
   | --- | --- | --- | --- | --- |
   | d38 | d45 | | g57 | g58 |
   | e48 | f48 | | h57 | c58 |
   | g45 | g46 | | e53 | h58 |
   | i45 | e51 | | j62 | e62 |
   | d46 | i58 | | j44, j56, j61 | top + rail |
   | d47, c59 | bottom − rail | | j63 | top − rail |

5. If the rails on your breadboard stop in the middle, bridge the gap in the top +, top − and bottom − rails.
6. Connect the generator's **3V3** to the top + rail, a63 to **GPIO34** on the receiver, and the receiver's **GND** to the top − rail.

**Before plugging in,** check with the multimeter that the top + and − rails are not connected to each other. The electrolytic capacitors make the reading start low and climb, which is fine.

### 5. First power-up

1. Plug in the generator board. If a chip gets hot, unplug at once: it is probably backwards.
2. Measure e53 (MID) against a − rail. It should be close to **1.65 V**. If not, check IC2 and the two 10 kΩ resistors in column 59.
3. Plug in the receiver board and run:

   ```sh
   python desktop/stage3.py --adjust
   ```

   Turn the trimmers with a small screwdriver until it says both are set. They need up to 25 turns.

## Run the test

```sh
python desktop/stage3.py
```

It takes about two minutes. Add `--gen COMx --scope COMy` for other ports, and `--out name` for other file names. It writes `stage3.csv` (sine sweep), `stage3.shapes.csv`, `stage3.steps.csv` and `stage3.png` (chart), and refuses to overwrite earlier results.

| Part | What it does | Pass |
| --- | --- | --- |
| Sine sweep | Ten frequencies from 10 Hz to 500 kHz | Right frequency, no more than 3 dB smaller than at 1 kHz, at most 5% left over |
| Shapes | All four at 10 Hz, 1 kHz and 100 kHz | Matches the right shape best, at most 8% left over |
| Ladder steps | Every code from 0 to 255, up and back down | Each one is higher than the one before |

"Left over" is what remains after subtracting the perfect wave: noise, distortion and leftover steps. The limits are choices made for this test, because the roadmap only says which waves must work.

If some ladder steps do not rise, the script asks you to turn OFFSET a little and measures again. The receiver's converter has uneven steps of its own, which move to other codes when the voltage shifts. A fault in the ladder stays at the same code.

### How it measures 500 kHz with a slow converter

The receiver takes at most about 500,000 readings per second, far too few to draw a 500 kHz wave directly. The wave repeats exactly, though, so readings taken over thousands of cycles each land on a slightly different part of it. Sorted by position, they draw one clean cycle.

The converter's own loss at these speeds has never been measured. If the sine shrinks at 500 kHz, part of that may be the receiver.

## Use it from the app

`python desktop/scope.py` recognises the new sketch when you connect GEN. The frequency box then goes to 500 kHz, and the voltage boxes disappear because the trimmers set the voltages. The live trace only follows waves up to a few kilohertz. The app's **Sine sweep** still needs the old generator sketch.

## What the simulation says

Simulated with ngspice, using a simplified op amp model with the MCP6022's published speed (10 MHz, 7 V/µs) and 4 pF of stray capacitance at each ladder joint. Output set to 1.9 Vpp.

| Signal | Result |
| --- | --- |
| Sine at 500 kHz | About 4% smaller than at 100 kHz |
| Distortion, 50 to 500 kHz | 0.4 to 1.8% |
| 100 kHz square, 10 to 90% rise | About 0.45 µs, with about 5% overshoot |
| Smallest ladder step, 0.1% resistors | 0.65 of the average step in the worst of 3,000 ladders |

Most of the distortion comes from the ladder. Small steps travel through more resistors and arrive slightly later than large ones, which leaves small kinks. A real breadboard will add some more.

## Commands

115200 baud, one per line.

| Command | Reply |
| --- | --- |
| `SET <shape> <Hz>` | Same as `GET`. Shape 0 sine, 1 square, 2 triangle, 3 sawtooth |
| `GET` | `GEN2 <shape> <Hz set> <millihertz played>` |
| `HOLD <code>` | `OK HOLD <code>`. A steady level from 0 to 255 |

The table must hold a whole number of waves, so the played frequency can differ from the one set by up to about 0.013%.

Run `python -m unittest discover -s tests -p test_stage3.py -v` for the checks that need no boards.
