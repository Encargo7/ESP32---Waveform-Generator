"""Stage 3 test: how clean a signal can eight digital pins make?

    python -m pip install -r requirements.txt
    python desktop/stage3.py --ladder     check the resistor ladder with a multimeter
    python desktop/stage3.py --adjust     set the LEVEL and OFFSET trimmers
    python desktop/stage3.py              run the full test

Flash LadderGenerator.ino to the generator board and Receiver.ino to the other.
Close scope.py and any serial monitor first. Wiring and steps are in docs/stage3.md.

Writes PREFIX.steps.csv (the 256 steps), PREFIX.csv (sine sweep), PREFIX.shapes.csv
and PREFIX.png.

Waves faster than the converter are measured by taking samples over thousands of
cycles, each at a slightly different point of the wave, and sorting them by phase.
That only works because the wave repeats exactly.
"""
import argparse
from functools import lru_cache
from pathlib import Path
import sys
import time

import numpy as np
import serial

import burst
import scope
from stage1 import Receiver, TestError, write_csv

SHAPES = ("sine", "square", "triangle", "sawtooth")
SINE_HZ = (10, 100, 1000, 10_000, 50_000, 100_000, 200_000, 300_000, 400_000, 500_000)
SHAPE_HZ = (10, 1000, 100_000)
REFERENCE_HZ = 1000
# Output wanted during the test, inside the receiver's calibrated 0.32 to 2.80 V.
VPP, CENTRE, TOLERANCE = 2.0, 1.65, 0.1
# (capture rate, samples, converter clock divider). Above 100 kS/s the faster
# converter clock from stage 1 is needed to get a new reading for every sample.
CAPTURES = ((10_000, 8192, 0), (20_000, 8192, 0), (100_000, 4096, 0),
            *((rate, 4096, 8) for rate in range(150_100, 250_000, 3_700)))
ROLL_OFFS = (150e3, 250e3, 400e3, 600e3, 900e3, 1.5e6, 3e6)   # Hz, tried on each shape.
FREQUENCY_LIMIT = 0.001     # Relative.
LEFTOVER_LIMIT = 5.0        # Percent of the signal's RMS, for a sine.
SHAPE_LIMIT = 8.0           # The same for a shape, whose corners are never perfect.
DROP_LIMIT = -3.0           # dB at any frequency, relative to 1 kHz.


class Generator:
    def __init__(self, port):
        self.port = port
        self.buffer = b""
        reply = self.ask("GET", "GEN2 ", 8)
        self.original = tuple(map(int, reply.split()[1:3]))

    def ask(self, command, expected, timeout=3):
        """Send a command until a reply starting with the expected text arrives."""
        deadline, retry = time.monotonic() + timeout, 0
        while time.monotonic() < deadline:
            if time.monotonic() >= retry:
                self.port.write(command.encode() + b"\n")
                retry = time.monotonic() + 1
            self.buffer += self.port.read(max(1, self.port.in_waiting))
            *lines, self.buffer = self.buffer.split(b"\n")
            for line in lines:
                text = line.decode("ascii", errors="ignore").strip()
                if text.startswith("GEN1"):
                    raise TestError("The generator board still runs WaveformGenerator.ino. "
                                    "Upload LadderGenerator.ino to it.")
                if text.startswith(expected):
                    return text
                if text.startswith("ERR") and expected != "GEN2 ":
                    raise TestError(f"Generator: {text}")
        raise TestError("No reply from the generator. Check its port, and that it runs LadderGenerator.ino.")

    def play(self, shape, hz):
        """Returns the frequency really played, which differs by up to 0.013%."""
        played = int(self.ask(f"SET {shape} {hz}", f"GEN2 {shape} {hz} ").split()[3]) / 1000
        time.sleep(0.05)
        return played

    def hold(self, code):
        self.ask(f"HOLD {code}", f"OK HOLD {code}")
        time.sleep(0.005)


# Measuring

def widest_gap(hz, rate, count):
    """Largest part of the wave with no sample in it, as a fraction of a cycle."""
    phases = np.sort(np.arange(count) * (hz / rate) % 1)
    return max(np.diff(phases).max(), 1 - phases[-1] + phases[0])


def choose_capture(hz):
    """Pick the capture that samples every part of the wave."""
    best, best_gap = None, 1.0
    for capture in CAPTURES:
        rate, count, _ = capture
        folded = abs(hz - round(hz / rate) * rate)   # Where a sampled sine appears.
        cycles = folded * count / rate
        if folded > 0.45 * rate or cycles < (5 if folded == hz else 50):
            continue
        # The two boards' clocks differ slightly, so a good choice must not depend on them.
        gap = max(widest_gap(hz * (1 + error), rate, count) for error in (-2e-4, 0, 2e-4))
        if gap < best_gap - 1e-3:
            best, best_gap = capture, gap
    return best


def find_frequency(volts, rate, hz):
    """Frequency and RMS of the main sine in a burst, which may be faster than the rate."""
    cycles = round(hz / rate)
    folded = hz - cycles * rate
    t = np.arange(len(volts)) / rate
    spectrum = np.abs(np.fft.rfft((volts - volts.mean()) * np.hanning(len(volts)), 8 * len(volts)))
    bins = np.fft.rfftfreq(8 * len(volts), 1 / rate)
    # The board's own timer gives the rate to about 0.01%.
    near = np.abs(bins - abs(folded)) < 3 * rate / len(volts) + 5e-4 * hz
    if not near.any():
        return None
    fit = burst.fit_sine(volts, rate, bins[near][spectrum[near].argmax()])
    if fit is None:
        return None
    return cycles * rate + np.copysign(fit.hz, folded), fit


def ideal(shape, phase, hz, roll_off):
    """One of the four waves, from -1 to 1, with its edges softened by a filter."""
    angle = 2 * np.pi * np.asarray(phase)
    if shape == 0:
        return np.sin(angle)
    # Sixty harmonics cannot draw a perfect corner, so round it a little instead of ringing.
    roll_off = min(roll_off, 30 * hz)
    total = np.zeros_like(angle)
    for n in range(1, 60):
        if shape == 1:
            part = 4 / (np.pi * n) * np.sin(n * angle) if n % 2 else 0
        elif shape == 2:
            part = -8 / (np.pi * n) ** 2 * np.cos(n * angle) if n % 2 else 0
        else:
            part = -2 / (np.pi * n) * np.sin(n * angle)
        total = total + part * np.exp(-np.log(2) / 2 * (n * hz / roll_off) ** 2)
    return total


@lru_cache(maxsize=None)
def fine_table(shape, hz, roll_off):
    return ideal(shape, np.arange(8193) / 8192, hz, roll_off)


GRID = np.arange(512) / 512
IGNORED = 0.03      # Share of samples left out of the leftover: those caught inside a jump.


def fit_shape(phase, volts, shape, hz):
    """Best match of one wave to samples sorted by phase, trying every shift."""
    which = np.floor(phase * len(GRID)).astype(int) % len(GRID)
    counts = np.bincount(which, minlength=len(GRID))
    sums = np.bincount(which, volts, minlength=len(GRID))
    best = None
    for roll_off in ROLL_OFFS if shape else ROLL_OFFS[:1]:
        table = ideal(shape, GRID + 0.5 / len(GRID), hz, roll_off)
        spectrum = np.conj(np.fft.rfft(counts)), np.fft.rfft(table), np.fft.rfft(table ** 2)
        # Sums over all samples for every shift at once.
        x = np.fft.irfft(np.conj(spectrum[0] * spectrum[1]), len(GRID))
        xx = np.fft.irfft(np.conj(spectrum[0] * spectrum[2]), len(GRID))
        xy = np.fft.irfft(np.conj(np.conj(np.fft.rfft(sums)) * spectrum[1]), len(GRID))
        n, y = len(volts), volts.sum()
        spread = xx - x * x / n
        size = np.where(spread > 0, (xy - x * y / n) / np.maximum(spread, 1e-12), 0)
        explained = size * (xy - x * y / n) * (size > 0)   # An inverted wave does not count.
        shift = int(explained.argmax())
        # Refine the shift, then measure without the grid's rounding.
        for fine in np.linspace(-1, 1, 21) / len(GRID):
            offset = shift / len(GRID) + fine
            model = np.interp((phase - offset) % 1 * 8192, np.arange(8193), fine_table(shape, hz, roll_off))
            slope, base = np.polyfit(model, volts, 1)
            miss = (volts - base - slope * model) ** 2
            leftover = float(np.sqrt(np.sort(miss)[:round(len(miss) * (1 - IGNORED))].mean()))
            if slope > 0 and (best is None or leftover < best["leftover"]):
                best = dict(leftover=leftover, vpp=2 * slope, offset=base, shift=offset, roll_off=roll_off)
    return best


def measure_sine(rx, hz, played, bursts=3):
    """Median of several bursts. Missing values stay None."""
    rate, count, divider = choose_capture(hz)
    found = []
    for _ in range(bursts):
        result = rx.burst(rate, count, divider)
        if result is None or result.flags or len(result.raw) != count:
            continue
        measured = find_frequency(scope.volts(result.counts), result.rate, played)
        if measured:
            found.append((measured[0], measured[1].rms, measured[1].residual))
    row = dict(hz=hz, played=played, rate=rate, bursts=bursts, good=len(found), read=None, rms=None, leftover=None)
    if found:
        read, rms, residual = np.median(found, axis=0)
        row.update(read=float(read), rms=float(rms), leftover=float(100 * residual / rms))
    return row


def measure_shape(rx, shape, hz, played):
    """Capture one wave and see which of the four shapes it matches best."""
    rate, count, divider = choose_capture(hz)
    row = dict(shape=shape, hz=hz, looks_like=None, vpp=None, leftover=None, rise=None, phase=None, volts=None)
    result = rx.burst(rate, count, divider)
    if result is None or result.flags or len(result.raw) != count:
        return row
    volts = scope.volts(result.counts)
    measured = find_frequency(volts, result.rate, played)
    if measured is None:
        return row
    turns = np.arange(count) * (measured[0] / result.rate)
    fits = [fit_shape(turns % 1, volts, s, hz) for s in range(4)]
    winner = min((s for s in range(4) if fits[s]), key=lambda s: fits[s]["leftover"])
    if winner:
        # Harmonics pull the measured frequency off a little, which smears the edges.
        # The wave then shifts between the first and second half, which shows by how much.
        half = count // 2
        early, late = (fit_shape(turns[part] % 1, volts[part], winner, hz)
                       for part in (slice(0, half), slice(half, None)))
        if early and late:
            slip = (late["shift"] - early["shift"] + 0.5) % 1 - 0.5
            turns = turns - np.arange(count) * slip / half
            fits[winner] = fit_shape(turns % 1, volts, winner, hz) or fits[winner]
    phase, fit = turns % 1, fits[winner]
    row.update(looks_like=winner, vpp=fit["vpp"], leftover=100 * fit["leftover"] / float(volts.std()),
               phase=(phase - fit["shift"]) % 1, volts=volts)
    # Only fast square and sawtooth waves show how steep an edge can be.
    if winner in (1, 3) and hz >= 50_000:
        row["rise"] = 0.35 / fit["roll_off"]
    return row


def measure_steps(gen, rx, say=print):
    """Average voltage at each of the 256 codes, once going up and once coming down."""
    rounds = []
    for codes in (range(256), range(255, -1, -1)):
        levels = np.full(256, np.nan)
        for code in codes:
            gen.hold(code)
            for _ in range(3):
                result = rx.burst(100_000, 512, 0)
                if result is not None and not result.flags and len(result.raw) == 512:
                    levels[code] = scope.volts(result.counts).mean()
                    break
            else:
                raise TestError(f"The receiver sent no valid reading at step {code}.")
        rounds.append(levels)
        say(f"  steps: round {len(rounds)} of 2")
    return np.mean(rounds, axis=0)


def step_sizes(levels):
    """Each step relative to the average one, which is 1."""
    return np.diff(levels) / ((levels[-1] - levels[0]) / 255)


def stuck_steps(*runs):
    """Codes that never rise from the one before, in any run.

    The receiver's converter has uneven steps of its own. Those stay at one voltage,
    so after moving the OFFSET trimmer they show up at another code. Ladder faults stay.
    """
    return [int(i) + 1 for i in np.flatnonzero(np.all([step_sizes(r) <= 0 for r in runs], axis=0))]


def fault_hint(code):
    """The largest bit that changes at a step is the likely culprit."""
    bit = int(code ^ (code - 1)).bit_length() - 1
    return f"step {code - 1} to {code}: look at the resistors around D{bit}"


# Reports

def level_error(row, reference):
    return 20 * np.log10(row["rms"] / reference) if row["rms"] and reference else None


def sine_problems(row, reference):
    if row["read"] is None:
        return ["no clear sine"]
    out = []
    if abs(row["read"] / row["played"] - 1) > FREQUENCY_LIMIT:
        out.append("wrong frequency")
    if row["leftover"] > LEFTOVER_LIMIT:
        out.append("distorted or noisy")
    drop = level_error(row, reference)
    if drop is None:
        out.append("no 1 kHz reference")
    elif drop < DROP_LIMIT:
        out.append("too small")
    return out


def shape_problems(row):
    if row["looks_like"] is None:
        return ["no clear wave"]
    if row["looks_like"] != row["shape"]:
        return [f"looks like a {SHAPES[row['looks_like']]}"]
    return ["does not match well"] if row["leftover"] > SHAPE_LIMIT else []


def hertz(hz):
    return f"{hz/1000:g} kHz" if hz >= 1000 else f"{hz:g} Hz"


def reference_level(sines):
    return next((r["rms"] for r in sines if r["hz"] == REFERENCE_HZ), None)


def report(runs, sines, shapes, say=print):
    """Print the results. True only if every part of the pass test is met."""
    stuck = stuck_steps(*runs)
    sizes = step_sizes(runs[0])
    say(f"\nLadder: smallest step {sizes.min():.2f}, largest {sizes.max():.2f} (1 is perfect, "
        "and part of the difference is the receiver)")
    for code in stuck:
        say(f"  does not rise at {fault_hint(code)}")

    reference = reference_level(sines)
    say(f"\n{'Sine':>10} {'Measured':>14} {'Size vs 1 kHz':>14} {'Leftover':>9}")
    bad = 0
    for row in sines:
        problems = sine_problems(row, reference)
        bad += bool(problems)
        drop = level_error(row, reference)
        read = "-" if row["read"] is None else f"{row['read']:,.1f} Hz"
        size = "-" if drop is None else f"{drop:+.2f} dB"
        left = "-" if row["leftover"] is None else f"{row['leftover']:.1f}%"
        say(f"{hertz(row['hz']):>10} {read:>14} {size:>14} {left:>9}  {', '.join(problems)}".rstrip())
    say(f"\n{'Shape':>10} {'Speed':>8} {'Size':>9} {'Leftover':>9}")
    for row in shapes:
        problems = shape_problems(row)
        bad += bool(problems)
        size = "-" if row["vpp"] is None else f"{row['vpp']:.2f} Vpp"
        left = "-" if row["leftover"] is None else f"{row['leftover']:.1f}%"
        note = "" if row["rise"] is None else f"edges about {row['rise']*1e6:.1f} us"
        say(f"{SHAPES[row['shape']]:>10} {hertz(row['hz']):>8} {size:>9} {left:>9}  "
            f"{', '.join(problems + [note] * bool(note))}".rstrip())
    say(f"\nAll 256 steps rise in order: {'PASS' if not stuck else 'NOT MET'}")
    say(f"Sine to 500 kHz and all four shapes to 100 kHz: {'PASS' if not bad else 'NOT MET'}")
    return not stuck and not bad


def save(prefix, runs, sines, shapes):
    header = ["Code"] + [f"Volts run {i+1}" for i in range(len(runs))]
    write_csv(f"{prefix}.steps.csv", header, [[code, *(run[code] for run in runs)] for code in range(256)])
    reference = reference_level(sines)
    write_csv(f"{prefix}.csv", ("Set Hz", "Played Hz", "Measured Hz", "Capture rate S/s", "Good bursts",
                                "Bursts", "V RMS", "dB vs 1 kHz", "Leftover %", "Problems"),
              [[r["hz"], r["played"], r["read"], r["rate"], r["good"], r["bursts"], r["rms"],
                level_error(r, reference), r["leftover"], "; ".join(sine_problems(r, reference))] for r in sines])
    write_csv(f"{prefix}.shapes.csv", ("Shape", "Set Hz", "Looks like", "Vpp", "Leftover %", "Edge time s", "Problems"),
              [[SHAPES[r["shape"]], r["hz"], None if r["looks_like"] is None else SHAPES[r["looks_like"]],
                r["vpp"], r["leftover"], r["rise"], "; ".join(shape_problems(r))] for r in shapes])


def plot(runs, sines, shapes, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ink, muted, blue = "#191919", "#666666", "#257de0"
    fig = plt.figure(figsize=(9, 9), layout="constrained")
    grid = fig.add_gridspec(3, 4)
    steps, sweep = fig.add_subplot(grid[0, :]), fig.add_subplot(grid[1, :])
    waves = [fig.add_subplot(grid[2, i]) for i in range(4)]

    steps.plot(range(1, 256), step_sizes(runs[0]), color=blue, linewidth=1, zorder=3)
    steps.axhline(0, color=ink, linewidth=1)
    steps.set_title("Size of each ladder step (1 is perfect, 0 or less fails)", loc="left", color=ink, fontsize=11)
    steps.set_xlabel("Code", color=muted)
    steps.set_xlim(0, 256)
    steps.set_ylim(min(-0.2, steps.get_ylim()[0]), max(2, steps.get_ylim()[1]))

    reference = reference_level(sines)
    points = [(r["hz"], drop) for r in sines if (drop := level_error(r, reference)) is not None]
    if points:
        sweep.plot(*zip(*points), color=blue, linewidth=2, marker="o", markersize=7, zorder=3)
    sweep.axhline(DROP_LIMIT, color=muted, linewidth=1, linestyle="--")
    sweep.annotate("limit", (0.005, DROP_LIMIT), xycoords=("axes fraction", "data"), xytext=(0, 3),
                   textcoords="offset points", color=muted, fontsize=9)
    sweep.set_title("Sine size relative to 1 kHz (dB)", loc="left", color=ink, fontsize=11)
    sweep.set_xscale("log")
    sweep.set_xticks([10, 100, 1000, 10_000, 100_000, 500_000], ["10 Hz", "100 Hz", "1 kHz", "10 kHz", "100 kHz", "500 kHz"])
    sweep.minorticks_off()
    sweep.set_ylim(min(-3.5, sweep.get_ylim()[0]), max(0.5, sweep.get_ylim()[1]))

    fastest = [r for r in shapes if r["hz"] == max(SHAPE_HZ)]
    for ax, name, row in zip(waves, SHAPES, fastest):
        if row["phase"] is not None:
            t = np.concatenate((row["phase"], row["phase"] + 1)) / row["hz"] * 1e6
            ax.plot(t, np.tile(row["volts"], 2), ".", color=blue, markersize=1.5)
        ax.set_title(f"{name.capitalize()}, {hertz(row['hz'])}", loc="left", color=ink, fontsize=11)
        ax.set_ylim(0, 3.3)
        ax.set_xlabel("µs", color=muted)
    waves[0].set_ylabel("V", color=muted)
    for ax in (steps, sweep, *waves):
        ax.grid(axis="y", color="#e6e6e6", linewidth=0.8)
        ax.tick_params(colors=muted, length=0)
        for side in ax.spines.values():
            side.set_visible(False)
    fig.savefig(path, dpi=160, facecolor="white")
    plt.close(fig)


# What the user runs

def read_output(rx):
    """Lowest and highest voltage of a slow wave, ignoring rare outliers."""
    result = rx.burst(20_000, 4096, 0)
    if result is None or not len(result.raw):
        return None
    return tuple(np.percentile(scope.volts(result.counts), (0.2, 99.8)))


def adjusted(low, high):
    return abs(high - low - VPP) <= TOLERANCE and abs((high + low) / 2 - CENTRE) <= TOLERANCE


def advice(low, high):
    if high - low < 0.05:
        return "no wave: check power, the ladder wires and LEVEL"
    out = []
    if abs(high - low - VPP) > TOLERANCE:
        out.append("LEVEL " + ("down" if high - low > VPP else "up"))
    if abs((high + low) / 2 - CENTRE) > TOLERANCE:
        out.append("OFFSET " + ("down" if (high + low) / 2 > CENTRE else "up"))
    return ", ".join(out) or "good"


def adjust(gen, rx, say=print, limit=600):
    """Show the output while the user turns the trimmers, until it stays right."""
    gen.play(0, 100)
    say(f"Turn LEVEL until the size is {VPP:g} Vpp, and OFFSET until the middle is {CENTRE:g} V.")
    say("Up and down below mean the reading. Turn the screw the other way if it goes wrong.\n")
    good, deadline = 0, time.monotonic() + limit
    while good < 5:
        if time.monotonic() > deadline:
            raise TestError("Stopped waiting for the trimmers.")
        levels = read_output(rx)
        if levels is None:
            raise TestError("The receiver stopped answering.")
        low, high = levels
        good = good + 1 if adjusted(low, high) else 0
        say(f"  size {high-low:.2f} Vpp   middle {(high+low)/2:.2f} V   {advice(low, high)}")
        time.sleep(0.2)
    say("\nBoth trimmers are set.")


def ladder_check(gen, ask=input, say=print):
    """Walk through one bit at a time with a multimeter on the ladder's output."""
    say("Set the multimeter to DC volts. Black probe on ground, red probe on the ladder output (row 38).")
    say("Type each reading in volts and press Enter.\n")

    def reading(prompt):
        while True:
            try:
                return float(ask(prompt).strip().lower().rstrip("v").replace(",", "."))
            except ValueError:
                say("  Please type a number such as 1.65")

    gen.hold(255)
    top = reading("All pins on, expect about 3.29 V: ")
    if not 3.0 < top < 3.5:
        say("\nThat is far off. Check 3V3, ground, and that the ladder output is not connected to the op amp yet.")
        return False
    full, faults = top * 256 / 255, []
    for bit in range(7, -1, -1):
        gen.hold(1 << bit)
        expected = full / 2 ** (8 - bit)
        value = reading(f"Only D{bit} on, expect {expected:.3f} V: ")
        if abs(value - expected) > 0.004 + 0.003 * expected:
            faults.append(bit)
            say("  That is off.")
    if faults:
        say(f"\nCheck these first: {', '.join(f'D{b}' for b in faults)}. For each one, check its wire, "
            "its 10k resistor, and the resistor pairs beside it.")
    else:
        say("\nThe ladder is right. Unplug the board before you go on.")
    return not faults


def run(gen, rx, ask=input, say=print):
    """The full test. Returns ladder runs, sine rows and shape rows."""
    gen.play(0, 100)
    levels = read_output(rx)
    if levels is None:
        raise TestError("The receiver stopped answering.")
    if not adjusted(*levels):
        raise TestError(f"The output is {levels[1]-levels[0]:.2f} Vpp around {sum(levels)/2:.2f} V, but this test needs "
                        f"{VPP:g} Vpp around {CENTRE:g} V. Run: python desktop/stage3.py --adjust")
    sines = []
    for hz in SINE_HZ:
        sines.append(measure_sine(rx, hz, gen.play(0, hz)))
    say("  sine sweep done")
    shapes = [measure_shape(rx, shape, hz, gen.play(shape, hz)) for hz in SHAPE_HZ for shape in range(4)]
    say("  shapes done")
    runs = [measure_steps(gen, rx, say)]
    if stuck_steps(*runs):
        gen.play(0, 100)
        ask("\nSome steps did not rise. The receiver may be the cause. To tell, turn OFFSET by about\n"
            "half a turn, then press Enter to measure the steps again. ")
        runs.append(measure_steps(gen, rx, say))
    return runs, sines, shapes


def main(argv=None):
    p = argparse.ArgumentParser(description="Stage 3 test of the resistor ladder generator")
    p.add_argument("--gen", default="COM6", help="port of the generator board (default %(default)s)")
    p.add_argument("--scope", default="COM7", help="port of the receiver board (default %(default)s)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--ladder", action="store_true", help="check the ladder with a multimeter and stop")
    mode.add_argument("--adjust", action="store_true", help="set the two trimmers and stop")
    p.add_argument("--out", default="stage3", help="start of the output file names")
    args = p.parse_args(argv)
    outputs = [Path(args.out + end) for end in (".csv", ".shapes.csv", ".steps.csv", ".png")]
    taken = [str(path) for path in outputs if path.exists()]
    if taken and not (args.ladder or args.adjust):
        p.error(f"{taken[0]} already exists. Choose another --out name.")

    try:
        with serial.Serial(args.gen, 115200, timeout=0.05, write_timeout=1) as gen_port:
            gen = Generator(gen_port)
            if args.ladder:
                return 0 if ladder_check(gen) else 1
            with serial.Serial(args.scope, 921600, timeout=0.05, write_timeout=1) as scope_port:
                rx = Receiver(scope_port)
                if args.adjust:
                    adjust(gen, rx)
                    return 0
                print("Connected. The full test takes about two minutes, so leave the wires alone.")
                try:
                    runs, sines, shapes = run(gen, rx)
                finally:
                    try:
                        gen.play(*gen.original)
                    except (TestError, OSError):
                        pass    # The first problem matters more than this one.
    except KeyboardInterrupt:
        print("\nStopped. Nothing was saved.")
        return 2
    except (TestError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    save(args.out, runs, sines, shapes)
    passed = report(runs, sines, shapes)
    try:
        plot(runs, sines, shapes, f"{args.out}.png")
    except ImportError:
        print("\nNo chart. To get one, run: python -m pip install matplotlib")
    print("\nSaved:")
    for path in outputs:
        if path.exists():
            print(f"  {path.resolve()}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
