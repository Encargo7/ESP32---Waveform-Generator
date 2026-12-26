"""Stage 1 test: how fast is the ESP32's built-in converter still usable?

    python -m pip install -r requirements.txt
    python desktop/stage1.py --scope COM7 --gen COM6

Close scope.py and any serial monitor first. Wiring is the usual loopback:
generator GPIO25 -> 1 kOhm -> receiver GPIO34, grounds joined.

Writes PREFIX.csv (one row per rate), PREFIX.bursts.csv (one row per burst),
PREFIX.repeat.csv (the 900 Hz check) and PREFIX.png.
"""
import argparse
import csv
from pathlib import Path
import sys
import time

import numpy as np
import serial

import burst
import scope

TONE = 1000            # Hz
SINE = (0, TONE, 2000, 1650)    # Shape, Hz, mVpp, mV offset
STEADY = (0, TONE, 0, 1650)     # Same offset, no signal: shows converter noise
COUNT = 4096
LIMIT = 2.0            # Percent, from the roadmap's pass test
SUMMARY = ("Rate set S/s", "Rate measured S/s", "Sine bursts", "Lost or faulty bursts",
           "H1 V RMS", "H1 spread V RMS", "Error vs 10 kS/s %", "Noise mV RMS",
           "New readings %", "New readings per s", "Start retries")


class TestError(Exception):
    pass


class Generator:
    def __init__(self, port):
        self.port = port
        self.buffer = b""
        self.original = self.ask(b"GET\n", 8)

    def ask(self, command, timeout, expected=None):
        """Repeat the command until the generator reports its settings."""
        deadline = time.monotonic() + timeout
        retry = 0
        while time.monotonic() < deadline:
            if time.monotonic() >= retry:
                self.port.write(command)
                retry = time.monotonic() + 3
            self.buffer += self.port.read(256)
            *lines, self.buffer = self.buffer.split(b"\n")
            for line in lines:
                parts = line.decode("ascii", errors="ignore").split()
                if parts[:1] == ["ERR"] and expected:
                    raise TestError("Generator: " + " ".join(parts))
                if len(parts) == 5 and parts[0] == "GEN1" and all(p.isdigit() for p in parts[1:]):
                    values = tuple(map(int, parts[1:]))
                    if expected in (None, values):
                        return values
        raise TestError("No reply from the generator. Check its port and firmware.")

    def set(self, values):
        self.ask(b"SET %d %d %d %d\n" % values, 9, values)
        time.sleep(0.25)


class Receiver:
    def __init__(self, port):
        self.port = port
        self.samples = scope.Samples()
        self.wait(lambda: len(self.samples.values), 8,
                  "No data from the receiver. Check its port and flash the current Receiver.ino.")

    def wait(self, ready, timeout, message):
        deadline = time.monotonic() + timeout
        while not ready():
            if time.monotonic() > deadline:
                raise TestError(message)
            self.samples.feed(self.port.read(max(1, self.port.in_waiting)))

    def burst(self, rate, count, divider):
        """Return a burst, or None if nothing valid arrived."""
        self.samples.burst = None
        self.port.write(burst.request(rate, count, divider))
        try:
            self.wait(lambda: self.samples.burst is not None, count/rate + count*2/90_000 + 2, "")
        except TestError:
            return None
        return self.samples.burst

    def restart_stream(self):
        """Drop samples that arrived earlier, such as while the generator changed."""
        self.port.reset_input_buffer()
        self.samples = scope.Samples()

    def live(self, hz):
        """One 0.8 s capture from the live stream, measured like the sine sweep."""
        self.restart_stream()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            self.samples.values.clear()
            gaps = self.samples.gaps
            self.wait(lambda: len(self.samples.values) >= scope.FFT_N, 5, "The live stream stopped.")
            if gaps == self.samples.gaps:
                point = scope.sweep_point(self.samples.values, hz)
                if point is not None:
                    return point
        raise TestError(f"No stable {hz} Hz signal. Check the wiring.")


def measure(result, steady):
    """Turn one burst into a row of numbers. Missing values stay None."""
    row = dict(rate=None, sequence=None, starts=None, ok=False, note="no valid frame",
               h1=None, residual=None, noise=None, new=None, reversed=None)
    if result is None:
        return row
    row.update(sequence=result.sequence, starts=result.starts, note=", ".join(result.problems))
    if len(result.raw) != COUNT:
        return row
    row["rate"] = result.rate
    row["ok"] = result.flags == 0
    volts = scope.volts(result.counts)
    if steady:
        row["noise"] = float(volts.std())
        if result.keep == 1:
            row["new"] = burst.new_reading_fraction(result.counts)
    else:
        fit = burst.fit_sine(volts, result.rate, TONE)
        if fit is None:
            row.update(ok=False, note=row["note"] or "no 1 kHz sine found")
        else:
            row.update(h1=fit.rms, residual=fit.residual)
        if result.keep == 1 and result.requested == 100_000:
            row["reversed"] = burst.pairs_look_reversed(result.raw)
    return row


def median(rows, key):
    values = [row[key] for row in rows if row[key] is not None]
    return float(np.median(values)) if values else None


def summarise(rows, rates):
    """One summary per rate. Errors are relative to the 10 kS/s amplitude."""
    out = []
    for rate in rates:
        sine = [r for r in rows if r["set"] == rate and r["kind"] == "sine"]
        steady = [r for r in rows if r["set"] == rate and r["kind"] == "steady"]
        good = [r for r in sine if r["ok"]]
        levels = [r["h1"] for r in good]
        measured, new = median(sine + steady, "rate"), median(steady, "new")
        out.append(dict(
            set=rate, rate=measured, bursts=len(sine), lost=len(sine) - len(good),
            h1=median(good, "h1"), spread=max(levels) - min(levels) if levels else None,
            noise=median(steady, "noise"), new=new,
            new_rate=new * measured if new is not None and measured else None,
            retries=sum(r["starts"] - 1 for r in sine + steady if r["starts"])))
    reference = out[0]["h1"]
    for s in out:
        s["error"] = 100 * (s["h1"] / reference - 1) if s["h1"] and reference else None
    return out


def highest_pass(summary):
    """Fastest rate that is within the limit, along with every slower rate."""
    best = None
    for s in summary:
        if s["error"] is None or abs(s["error"]) > LIMIT:
            break
        best = s["set"]
    return best


def label(rate):
    return f"{rate/1e6:g} MS/s" if rate >= 1e6 else f"{rate/1e3:g} kS/s"


def plot(summary, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ink, muted, blue = "#191919", "#666666", "#257de0"
    x = [s["set"] for s in summary]
    fig, axes = plt.subplots(3, 1, figsize=(8, 9), sharex=True, layout="constrained")
    panels = (("error", 1, "1 kHz amplitude, difference from 10 kS/s (%)", "{:+.2f}"),
              ("noise", 1000, "Noise on a steady 1.65 V (mV RMS)", "{:.1f}"),
              ("new_rate", 1e-3, "New readings per second (thousands)", "{:,.0f}"))
    for ax, (key, scale, title, form) in zip(axes, panels):
        points = [(a, s[key] * scale) for a, s in zip(x, summary) if s[key] is not None]
        ax.set_title(title, loc="left", color=ink, fontsize=11)
        if points:
            ax.plot(*zip(*points), color=blue, linewidth=2, marker="o", markersize=8, zorder=3)
        for a, b in points:
            ax.annotate(form.format(b), (a, b), xytext=(0, 9), textcoords="offset points",
                        ha="center", color=ink, fontsize=9, zorder=4)
        ax.margins(y=0.25)
        ax.grid(axis="y", color="#e6e6e6", linewidth=0.8)
        ax.tick_params(colors=muted, length=0)
        for side in ax.spines.values():
            side.set_visible(False)
    axes[0].axhspan(-LIMIT, LIMIT, color="#efefef", zorder=0)
    axes[0].annotate(f"±{LIMIT:g}% pass band", (0.005, LIMIT), xycoords=("axes fraction", "data"),
                     xytext=(0, -3), textcoords="offset points", va="top", color=muted, fontsize=9)
    axes[2].plot(x, [a / 1000 for a in x], color=muted, linewidth=1, linestyle="--")
    axes[2].annotate("dashed: every sample is new", (0.005, 0.95), xycoords="axes fraction",
                     va="top", color=muted, fontsize=9)
    for ax in axes[1:]:
        ax.set_ylim(0, 1.25 * max((max(line.get_ydata()) for line in ax.lines), default=1))
    axes[2].set_xscale("log")
    axes[2].set_xticks(x, [label(a) for a in x])
    axes[2].minorticks_off()
    axes[2].set_xlabel("Sample rate set", color=muted)
    fig.savefig(path, dpi=160, facecolor="white")
    plt.close(fig)


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        writer.writerow(header)
        writer.writerows([["" if v is None else v for v in row] for row in rows])


def save(prefix, rows, summary, repeats):
    keys = ("round", "kind", "set", "rate", "sequence", "starts", "ok", "note", "h1",
            "residual", "noise", "new")
    write_csv(f"{prefix}.bursts.csv", ("Round", "Signal", "Rate set S/s", "Rate measured S/s",
              "Sequence", "Starts", "OK", "Problem", "H1 V RMS", "Residual V RMS", "Noise V RMS",
              "New reading fraction"), [[row[k] for k in keys] for row in rows])
    write_csv(f"{prefix}.csv", SUMMARY, [[
        s["set"], s["rate"], s["bursts"], s["lost"], s["h1"], s["spread"], s["error"],
        None if s["noise"] is None else 1000 * s["noise"],
        None if s["new"] is None else 100 * s["new"], s["new_rate"], s["retries"]]
        for s in summary])
    if repeats:
        write_csv(f"{prefix}.repeat.csv", ("Set Hz", "Capture", "Read Hz", "H1 V RMS"), repeats)


def run(gen, rx, bursts, steady, repeats, divider, say=print):
    """Collect every burst. Rates take turns so slow drift affects all of them."""
    rows = []
    for kind, signal, rounds in (("sine", SINE, bursts), ("steady", STEADY, steady)):
        gen.set(signal)
        for number in range(1, rounds + 1):
            for rate in burst.RATES:
                row = measure(rx.burst(rate, COUNT, divider), kind == "steady")
                rows.append(dict(row, set=rate, kind=kind, round=number))
            if number % 10 == 0 or number == rounds:
                say(f"  {kind}: {number} of {rounds} rounds")
    live = []
    for hz in (900, 1000) if repeats else ():
        gen.set((0, hz, 2000, 1650))
        for number in range(1, repeats + 1):
            point = rx.live(hz)
            live.append((hz, number, point[0], point[1]))
        say(f"  live stream: {hz} Hz, {repeats} captures")
    return rows, live


def report(rows, summary, repeats, say=print):
    def show(value, form):
        return "-" if value is None else form.format(value)

    say(f"\n{'Rate':>10} {'Measured':>11} {'Lost':>9} {'1 kHz error':>12} {'Noise':>9} {'New readings':>13}")
    for s in summary:
        lost = f"{s['lost']}/{s['bursts']}"
        noise = None if s["noise"] is None else 1000 * s["noise"]
        say(f"{label(s['set']):>10} {show(s['rate'], '{:,.0f}'):>11} {lost:>9} "
            f"{show(s['error'], '{:+.2f}%'):>12} {show(noise, '{:.1f} mV'):>9} "
            f"{show(s['new_rate'], '{:,.0f}/s'):>13}")
    votes = [r["reversed"] for r in rows if r["reversed"] is not None]
    if votes and (np.mean(votes) > 0.5) != burst.PAIRS_REVERSED:
        say("\nThe sample pairs are not in the assumed order. "
            f"Set PAIRS_REVERSED = {not burst.PAIRS_REVERSED} in desktop/burst.py and run again.")
    for hz in sorted({r[0] for r in repeats}):
        levels = [r[3] for r in repeats if r[0] == hz]
        say(f"\n{hz} Hz live stream: {len(levels)} captures, spread {1000*(max(levels)-min(levels)):.3f} mV "
            f"({100*(max(levels)-min(levels))/np.median(levels):.2f}%)")
    lost = sum(s["lost"] for s in summary)
    total = sum(s["bursts"] for s in summary)
    best = highest_pass(summary)
    complete = lost == 0 and min(s["bursts"] for s in summary) >= 100
    say(f"\nNo losses in 100 bursts per rate: {'PASS' if complete else 'NOT MET'} ({lost} lost or faulty of {total})")
    say(f"Highest rate within {LIMIT:g}%: {label(best) if best else 'none'}")
    return complete


def main(argv=None):
    p = argparse.ArgumentParser(description="Stage 1 test of the ESP32's built-in converter")
    p.add_argument("--scope", default="COM7", help="receiver port (default %(default)s)")
    p.add_argument("--gen", default="COM6", help="generator port (default %(default)s)")
    p.add_argument("--out", default="stage1", help="start of the output file names")
    p.add_argument("--bursts", type=int, default=100, help="sine bursts per rate")
    p.add_argument("--steady", type=int, default=20, help="steady-voltage bursts per rate")
    p.add_argument("--repeats", type=int, default=10, help="live captures at 900 Hz and 1 kHz")
    p.add_argument("--clock-divider", type=int, default=0, metavar="N",
                   help="experiment: clock the converter at 80 MHz / N, N from 2 to 16 (driver default 16)")
    args = p.parse_args(argv)
    if args.bursts < 1 or args.steady < 1 or args.repeats < 0:
        p.error("--bursts and --steady must be at least 1")
    if args.clock_divider and not 2 <= args.clock_divider <= 16:
        p.error("--clock-divider must be from 2 to 16")
    outputs = [Path(args.out + end) for end in (".csv", ".bursts.csv", ".repeat.csv", ".png")]
    taken = [str(path) for path in outputs if path.exists()]
    if taken:
        p.error(f"{taken[0]} already exists. Choose another --out name.")

    try:
        with serial.Serial(args.gen, 115200, timeout=0.05, write_timeout=1) as gen_port, \
                serial.Serial(args.scope, 921600, timeout=0.05, write_timeout=1) as scope_port:
            gen, rx = Generator(gen_port), Receiver(scope_port)
            print("Connected. The full test takes a few minutes.")
            try:
                rows, repeats = run(gen, rx, args.bursts, args.steady, args.repeats, args.clock_divider)
            finally:
                try:
                    gen.set(gen.original)
                except (TestError, OSError):
                    print("Could not restore the generator settings. Check them in the app.")
    except (TestError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    summary = summarise(rows, burst.RATES)
    save(args.out, rows, summary, repeats)
    complete = report(rows, summary, repeats)
    try:
        plot(summary, f"{args.out}.png")
    except ImportError:
        print("\nNo chart. To get one, run: python -m pip install matplotlib")
    print("\nSaved:")
    for path in outputs:
        if path.exists():
            print(f"  {path.resolve()}")
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
