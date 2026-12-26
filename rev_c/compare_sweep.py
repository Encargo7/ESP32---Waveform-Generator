"""Compare a desktop/scope.py sweep export to the recorded loopback."""
import argparse
import csv
import math
from pathlib import Path


def compare(path):
    report = Path(__file__).resolve().parents[1] / "docs" / "sine-sweep.md"
    baseline = {}
    for line in report.read_text(encoding="utf-8").splitlines():
        cells = [s.strip() for s in line.strip("|").split("|")]
        if len(cells) == 7 and cells[0].isdigit():
            baseline[int(cells[0])] = float(cells[2])
    if set(baseline) != {10, 20, 50, 100, 200, 500, 1000}:
        raise ValueError("Expected seven reference points in docs/sine-sweep.md")
    levels = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            f, h = float(row["Set Hz"]), float(row["H1 V RMS"])
            if f in levels or not math.isfinite(f) or f <= 0:
                raise ValueError(f"Invalid or duplicate frequency {f}")
            if not math.isfinite(h) or h <= 0:
                raise ValueError(f"Invalid fundamental at {f} Hz")
            if float(row["Sine Vpp set"]) != 2 or float(row["Offset V set"]) != 1.65:
                raise ValueError("Use 2 Vpp and 1.65 V offset for this comparison")
            levels[f] = h
    missing = sorted(baseline.keys() - levels.keys())
    if missing:
        raise ValueError(f"Missing reference frequencies in Hz {missing}")
    def db(data, f):
        return 20 * (math.log10(data[f]) - math.log10(data[10]))
    print("    Hz   baseline dB    test dB   change dB")
    for f in sorted(baseline):
        old, new = db(baseline, f), db(levels, f)
        print(f"{f:6d} {old:13.3f} {new:10.3f} {new-old:+11.3f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sweep", type=Path)
    try:
        compare(parser.parse_args().sweep)
    except (OSError, KeyError, TypeError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
