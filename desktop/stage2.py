"""Stage 2 test: how fast can one ESP32 read eight wires driven by another?

    python -m pip install -r requirements.txt
    python desktop/stage2.py --check      only check the wiring
    python desktop/stage2.py              check the wiring, then run the full test

Flash LinkCounter.ino to one board and LinkReceiver.ino to the other, and close
Serial Monitor. Wiring and steps are in docs/stage2.md.

Writes PREFIX.csv (one row per speed), PREFIX.bursts.csv (one row per burst)
and PREFIX.png.
"""
import argparse
import csv
from pathlib import Path
import struct
import sys
import time
import zlib

import numpy as np
import serial

BAUD = 921600
# D0 to D7, then the clock. Must match both sketches.
PINS = (23, 22, 21, 19, 18, 5, 17, 16, 4)
NAMES = tuple(f"GPIO{pin}" for pin in PINS)
CLOCK = 8
COUNT = 8192
DIVIDERS = (40, 20, 10, 8, 6, 5, 4, 3, 2)      # Clock = 40 MHz / divider.
TARGET = 5                                     # 8 MHz, from the roadmap's pass test.
PATTERNS = ("count", "noise")
# Memory layout and clock edge. Both are tried at every speed, best one wins.
SETUPS = ((1, 0), (1, 1), (3, 0), (3, 1))
RATE_LIMIT = 0.05
COUNTER_VERSION = "2"                          # From LinkCounter.ino's reply to ID.
MAGIC = b"LNK1"
# Matches Header in firmware/LinkReceiver/LinkReceiver.ino.
HEADER = struct.Struct("<4sHHIIIHH")
FLAGS = {1: "capture never finished, no usable clock", 2: "memory transfer error", 4: "input buffer filled up"}


class TestError(Exception):
    pass


def speed(divider):
    return 40e6 / divider


def label(divider):
    return f"{speed(divider)/1e6:.4g} MHz"


def pattern(name):
    """One pass of what LinkCounter.ino sends."""
    if name == "count":
        return np.arange(256, dtype=np.uint8)
    out, state = np.empty(4096, dtype=np.uint8), 0xACE1
    for i in range(len(out)):
        for _ in range(8):
            state = (state >> 1) ^ (0xB400 if state & 1 else 0)
        out[i] = state & 0xFF
    return out


class Positions:
    """Finds where in the pattern each captured sample belongs."""

    def __init__(self, name):
        self.table = pattern(name)
        self.window = 1 if name == "count" else 3
        self.where = {self.key(np.roll(self.table, -i)): i for i in range(len(self.table))}
        assert len(self.where) == len(self.table)

    def key(self, values):
        return bytes(values[:self.window])

    def offsets(self, samples):
        """Pattern position minus sample number, or -1 where nothing matches."""
        size, raw = len(self.table), bytes(samples)
        return np.array([(self.where[k] - i) % size if (k := raw[i:i + self.window]) in self.where else -1
                         for i in range(len(raw) - self.window + 1)])


POSITIONS = {name: Positions(name) for name in PATTERNS}


def check(samples, name):
    """Compare a burst with the pattern: wrong values, breaks and errors per wire.

    The burst may start anywhere in the pattern. After a missing or repeated
    sample everything is shifted, so nearly every later value counts as wrong.
    """
    where = POSITIONS[name]
    offsets = where.offsets(samples)
    known = offsets[offsets >= 0]
    if not len(known):
        return len(samples), 0, [0] * 8
    start = np.bincount(known).argmax()
    expected = where.table[(start + np.arange(len(samples))) % len(where.table)]
    # A break is a new offset that then holds, so single bad bits do not count.
    steady = [offsets[i] for i in range(0, len(offsets) - 7, 8)
              if offsets[i] >= 0 and (offsets[i:i + 8] == offsets[i]).all()]
    breaks = int(np.count_nonzero(np.diff(steady))) if steady else 0
    faults = samples ^ expected
    wires = [int(np.count_nonzero(faults >> bit & 1)) for bit in range(8)]
    return int(np.count_nonzero(faults)), breaks, wires


def pairs_swapped(samples, name):
    """True if swapping neighbours makes a bad burst perfect."""
    for first in (0, 1):
        part = samples[first:first + (len(samples) - first) // 2 * 2]
        if check(part.reshape(-1, 2)[:, ::-1].ravel(), name)[0] == 0:
            return True
    return False


class Board:
    def __init__(self, port):
        self.port = port

    def ask(self, command, expected, timeout=1.5):
        """Send a command until a line starting with the expected text comes back."""
        deadline = time.monotonic() + timeout
        buffer, retry = b"", 0
        self.port.reset_input_buffer()
        while time.monotonic() < deadline:
            if time.monotonic() >= retry:
                self.port.write(command.encode() + b"\n")
                retry = time.monotonic() + 0.5
            buffer += self.port.read(max(1, self.port.in_waiting))
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                # Text printed while the board starts can share the first line.
                text = line.decode("ascii", errors="ignore").strip()
                if expected in text:
                    return text[text.index(expected):]
        return None

    def must(self, command, expected):
        reply = self.ask(command, expected)
        if reply is None:
            raise TestError(f"The board on {self.port.port} stopped answering. "
                            "Unplug it, plug it back in and run this again.")
        return reply


def identify(counter, receiver):
    """Return the boards in the right order, whichever port each one is on."""
    # Opening a port restarts the board, so give it time.
    roles, versions = {}, {}
    for board in (counter, receiver):
        reply = board.ask("ID", "LINK ", 8)
        role = reply.split()[1] if reply else None
        if role not in ("counter", "receiver"):
            raise TestError(f"The board on {board.port.port} is not running a stage 2 sketch. Flash "
                            "LinkCounter.ino to one board and LinkReceiver.ino to the other.")
        if role in roles:
            raise TestError(f"Both boards are running the {role} sketch. "
                            "Flash the other sketch to one of them.")
        roles[role], versions[role] = board, reply.split()[2:]
    if versions["counter"] != [COUNTER_VERSION]:
        raise TestError(f"The sending board on {roles['counter'].port.port} has a different version of "
                        "LinkCounter.ino. Upload the one from this folder, then run this again.")
    return roles["counter"], roles["receiver"]


def check_wiring(counter, receiver):
    """Drive one wire at a time and see which receiver pins follow.

    Returns the faults, and the names of pins that something harmless pulls high.
    """
    def read(command):
        counter.must(command, f"OK {command}")
        return int(receiver.must("PINS", "OK PINS").split()[2])

    faults, pulled = [], []
    idle = read("SET 0")
    for i, name in enumerate(NAMES):
        follows = read(f"SET {1 << i}") & ~idle
        if idle:
            # A pin that is already high can only show a change by going low.
            follows |= idle & ~read(f"LOW {1 << i}")
        others = [NAMES[j] for j in range(len(PINS)) if j != i and follows >> j & 1]
        if follows >> i & 1:
            if others:
                faults.append(f"{name}: also reaches {', '.join(others)}, so those wires touch")
            elif idle >> i & 1:
                pulled.append(name)
        elif others:
            faults.append(f"{name}: arrives at receiver {', '.join(others)} instead")
        elif idle >> i & 1:
            faults.append(f"{name}: stays high even when the sending board pulls it low. The wire is "
                          "missing or loose, or one of its ends touches 3V3")
        else:
            faults.append(f"{name}: does not arrive")
    counter.must("STOP", "OK STOP")
    return faults, pulled


def parse(buffer):
    """Return (header fields, samples) for the first valid frame, or None."""
    start = buffer.find(MAGIC)
    while start >= 0:
        if len(buffer) >= start + HEADER.size:
            head = HEADER.unpack_from(buffer, start)
            end = start + HEADER.size + head[3]
            if head[3] <= COUNT and len(buffer) >= end + 4:
                if zlib.crc32(buffer[start + 4:end]) == struct.unpack_from("<I", buffer, end)[0]:
                    return head, np.frombuffer(buffer[start + HEADER.size:end], dtype=np.uint8)
        start = buffer.find(MAGIC, start + 1)
    return None


def burst(receiver, setup, count=COUNT):
    """Capture once. Returns None if no valid frame came back."""
    port = receiver.port
    port.reset_input_buffer()
    port.write(b"CAP %d %d %d\n" % (count, *setup))
    buffer, deadline = b"", time.monotonic() + 2
    while time.monotonic() < deadline:
        buffer += port.read(max(1, port.in_waiting))
        # Most of a frame is samples, so only look once it can be complete.
        if len(buffer) >= HEADER.size + 4 and (result := parse(buffer)):
            return result
    return None


def measure(result, divider, name):
    """Turn one burst into a row. It is good only if every value is right."""
    row = dict(ok=False, note="no valid frame", rate=None, wrong=None, breaks=None,
               wires=[None] * 8, samples=0)
    if result is None:
        return row
    (_, _, flags, count, timed, micros, _, _), samples = result
    notes = [text for bit, text in FLAGS.items() if flags & bit]
    if count:
        row["samples"] = count
        row["rate"] = timed / micros * 1e6 if micros else None
        row["wrong"], row["breaks"], row["wires"] = check(samples, name)
        if row["wrong"] and pairs_swapped(samples, name):
            notes.append("samples arrive in swapped pairs")
        if row["rate"] is None or abs(row["rate"] / speed(divider) - 1) > RATE_LIMIT:
            notes.append("clock speed is not what was set")
        row["ok"] = not notes and row["wrong"] == 0
    row["note"] = ", ".join(notes)
    return row


def run(counter, receiver, dividers, bursts, tries, say=print):
    """Collect every burst. Each speed first picks the setup with the fewest errors."""
    rows, best = [], SETUPS[0]
    for divider in dividers:
        def collect(kind, name, setup, amount):
            found = [dict(measure(burst(receiver, setup), divider, name), divider=divider,
                          kind=kind, pattern=name, setup=setup, number=n + 1) for n in range(amount)]
            rows.extend(found)
            return found

        counter.must(f"RUN {divider} 0", f"OK RUN {divider} 0")
        scores = {}
        for setup in SETUPS:
            found = collect("setup", "count", setup, tries)
            scores[setup] = (sum(not r["ok"] for r in found), sum(r["wrong"] or 0 for r in found))
        # Keep the previous setup unless another is better, so ties change nothing.
        best = min(SETUPS, key=lambda s: (scores[s], s != best))
        counted = collect("test", "count", best, bursts)
        counter.must(f"RUN {divider} 1", f"OK RUN {divider} 1")
        noisy = collect("test", "noise", best, bursts)
        bad = [sum(not r["ok"] for r in group) for group in (counted, noisy)]
        say(f"{label(divider):>10}  bad bursts: count {bad[0]}/{bursts}, noise {bad[1]}/{bursts}")
    counter.must("STOP", "OK STOP")
    return rows


def summarise(rows, dividers):
    out = []
    for divider in dividers:
        s = dict(divider=divider)
        here = [r for r in rows if r["divider"] == divider]
        test = [r for r in here if r["kind"] == "test"]
        rates = [r["rate"] for r in test if r["rate"]]
        s["rate"] = float(np.median(rates)) if rates else None
        s["setup"] = test[0]["setup"]
        s["clean_setups"] = [p for p in SETUPS if all(
            r["ok"] for r in here if r["kind"] == "setup" and r["setup"] == p)]
        for name in PATTERNS:
            group = [r for r in test if r["pattern"] == name]
            s[name] = dict(bursts=len(group), bad=sum(not r["ok"] for r in group),
                           samples=sum(r["samples"] for r in group),
                           wrong=sum(r["wrong"] or 0 for r in group),
                           breaks=sum(r["breaks"] or 0 for r in group))
        # Per-wire errors mean little once samples are missing, so use whole bursts.
        whole = [r["wires"] for r in test if r["wrong"] is not None and r["breaks"] == 0]
        s["wires"] = [sum(w[bit] for w in whole) for bit in range(8)]
        s["notes"] = sorted({note for r in test for note in r["note"].split(", ") if note})
        out.append(s)
    return out


def edge_name(setup):
    return ("rising", "falling")[setup[1]] + f" edge, layout {setup[0]}"


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        writer.writerow(header)
        writer.writerows([["" if v is None else v for v in row] for row in rows])


def save(prefix, rows, summary):
    write_csv(f"{prefix}.bursts.csv", (
        "Clock set Hz", "Phase", "Pattern", "Layout", "Edge", "Burst", "OK", "Problem",
        "Clock measured Hz", "Samples", "Wrong values", "Breaks",
        *(f"Errors {name}" for name in NAMES[:CLOCK])), [[
            speed(r["divider"]), r["kind"], r["pattern"], *r["setup"], r["number"], r["ok"], r["note"],
            r["rate"], r["samples"], r["wrong"], r["breaks"], *r["wires"]] for r in rows])
    write_csv(f"{prefix}.csv", (
        "Clock set Hz", "Clock measured Hz", "Setup used", "Clean setups of 4",
        *(f"{name} {what}" for name in PATTERNS
          for what in ("bursts", "bad bursts", "samples", "wrong values", "breaks")),
        "Problems"), [[
            speed(s["divider"]), s["rate"], edge_name(s["setup"]), len(s["clean_setups"]),
            *(s[name][key] for name in PATTERNS
              for key in ("bursts", "bad", "samples", "wrong", "breaks")),
            "; ".join(s["notes"])] for s in summary])


def plot(summary, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ink, muted, colors = "#191919", "#666666", ("#257de0", "#c2571a")
    x = np.arange(len(summary))
    fig, ax = plt.subplots(figsize=(9, 4.8), layout="constrained")
    for i, (name, title) in enumerate(zip(PATTERNS, ("Counting 0 to 255", "Random-looking values"))):
        clean = [100 * (1 - s[name]["bad"] / s[name]["bursts"]) for s in summary]
        bars = ax.bar(x + (i - 0.5) * 0.38, clean, 0.36, color=colors[i], label=title, zorder=3)
        ax.bar_label(bars, [f"{v:.0f}" for v in clean], padding=3, color=ink, fontsize=9)
    ax.set_title("Bursts captured with every value correct (%)", loc="left", color=ink, fontsize=12)
    ax.set_xticks(x, [label(s["divider"]) for s in summary])
    ax.set_xlabel("Clock speed", color=muted)
    ax.set_ylim(0, 112)
    ax.set_yticks(range(0, 101, 25))
    ax.grid(axis="y", color="#e6e6e6", linewidth=0.8)
    ax.tick_params(colors=muted, length=0)
    for side in ax.spines.values():
        side.set_visible(False)
    fig.legend(loc="outside lower left", ncols=2, frameon=False, labelcolor=ink)
    fig.savefig(path, dpi=160, facecolor="white")
    plt.close(fig)


def report(summary, say=print):
    """Print the table and the verdict. True only for a full pass at 8 MHz."""
    say(f"\n{'Clock':>10} {'Measured':>10} {'Count: bad':>11} {'Noise: bad':>11}  Setup used")
    for s in summary:
        rate = "-" if s["rate"] is None else f"{s['rate']/1e6:.2f} MHz"
        bad = [f"{s[name]['bad']}/{s[name]['bursts']}" for name in PATTERNS]
        say(f"{label(s['divider']):>10} {rate:>10} {bad[0]:>11} {bad[1]:>11}  "
            f"{edge_name(s['setup'])} ({len(s['clean_setups'])} of 4 setups clean)")
        for note in s["notes"]:
            say(f"{'':>12}{note}")
        if sum(s["wires"]):
            worst = int(np.argmax(s["wires"]))
            say(f"{'':>12}most errors on {NAMES[worst]} ({s['wires'][worst]:,} of {sum(s['wires']):,})")

    failed = [s for s in summary if s["count"]["bad"] or s["noise"]["bad"]]
    first = min(failed, key=lambda s: speed(s["divider"]), default=None)
    say(f"\nFirst speed with errors: {label(first['divider']) if first else 'none found'}")
    goal = next((s for s in summary if s["divider"] == TARGET), None)
    if goal is None:
        say("Pass test at 8 MHz: not run")
        return False
    done = goal["count"]
    passed = done["bad"] == 0 and done["bursts"] >= 100
    reason = f"{done['bad']} bad of {done['bursts']} bursts of {COUNT}"
    if done["bad"] == 0 and not passed:
        reason += ", but the pass test needs 100"
    say(f"Pass test at 8 MHz: {'PASS' if passed else 'NOT MET'} ({reason})")
    return passed


def main(argv=None):
    p = argparse.ArgumentParser(description="Stage 2 test of the ESP32's parallel input")
    p.add_argument("--counter", default="COM6", help="port of the sending board (default %(default)s)")
    p.add_argument("--receiver", default="COM7", help="port of the capturing board (default %(default)s)")
    p.add_argument("--check", action="store_true", help="check the wiring and stop")
    p.add_argument("--out", default="stage2", help="start of the output file names")
    p.add_argument("--bursts", type=int, default=100, help="bursts per speed and pattern")
    args = p.parse_args(argv)
    if args.bursts < 1:
        p.error("--bursts must be at least 1")
    outputs = [Path(args.out + end) for end in (".csv", ".bursts.csv", ".png")]
    taken = [str(path) for path in outputs if path.exists()]
    if taken and not args.check:
        p.error(f"{taken[0]} already exists. Choose another --out name.")

    try:
        with serial.Serial(args.counter, BAUD, timeout=0.05, write_timeout=1) as a, \
                serial.Serial(args.receiver, BAUD, timeout=0.05, write_timeout=1) as b:
            counter, receiver = identify(Board(a), Board(b))
            print(f"Sending board on {counter.port.port}, capturing board on {receiver.port.port}.")
            faults, pulled = check_wiring(counter, receiver)
            if faults:
                print("\nWiring problems (names are the sending board's pins):")
                for fault in faults:
                    print(f"  {fault}")
                print("\nFix these, then run this again. Unplug both boards while you move wires.")
                return 2
            print("Wiring is right: all nine wires arrive where they should.")
            if pulled:
                print(f"{', '.join(pulled)} rests high because of a part on one of the boards, such as "
                      "a pull-up resistor. The sending board can pull it low, so it is safe to test.")
            if args.check:
                return 0
            print("Running the full test. It takes several minutes, so leave the wires alone.\n")
            try:
                rows = run(counter, receiver, DIVIDERS, args.bursts, 5)
            except KeyboardInterrupt:
                counter.ask("STOP", "OK STOP")
                print("Stopped. Nothing was saved.")
                return 2
    except (TestError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    summary = summarise(rows, DIVIDERS)
    save(args.out, rows, summary)
    passed = report(summary)
    try:
        plot(summary, f"{args.out}.png")
    except ImportError:
        print("\nNo chart. To get one, run: python -m pip install matplotlib")
    print("\nSaved:")
    for path in outputs:
        if path.exists():
            print(f"  {path.resolve()}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
