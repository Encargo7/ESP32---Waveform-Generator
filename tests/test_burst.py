"""Burst format, measurements and the stage 1 test, against simulated boards."""
import contextlib
import csv
import io
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop"))
import numpy as np
import burst
import scope
import stage1
from test_pairs import packet


def frame(samples, requested=100_000, seq=0, flags=0, conversions=None, micros=None, keep=1, starts=1):
    n = len(samples)
    conversions = n * keep if conversions is None else conversions
    micros = round(conversions / keep / requested * 1e6) if micros is None else micros
    head = struct.pack("<4sHHIIIIHHHH", b"SCB1", seq, flags, requested, n, conversions, micros,
                       keep, 0, starts, 256)
    body = head + np.asarray(samples, dtype="<u2").tobytes()
    return body + struct.pack("<I", zlib.crc32(body[4:]))


def adc(volts):
    """Inverse of scope.volts."""
    return np.where(volts <= scope.JOIN, (volts - scope.INTERCEPT) / scope.GAIN,
                    scope.KNEE + (volts - scope.JOIN) / scope.UPPER_GAIN)


class Bench:
    """Both boards: a DAC holding each value for 50 us and a noisy converter."""
    def __init__(self, fastest=300_000, droop=0.0, lose=()):
        self.rng = np.random.default_rng(1)
        self.settings = (1, 25, 1000, 1500)
        self.fastest, self.droop, self.lose = fastest, droop, set(lose)
        self.seq = self.asked = self.live_seq = 0
        self.clock = 0.0

    def voltage(self, t):
        _, hz, pp, dc = self.settings
        held = np.floor(t * 20_000) / 20_000
        return (dc + pp / 2 * np.sin(2 * np.pi * hz * held)) / 1000

    def convert(self, t, gain=1.0):
        v = 1.65 + gain * (self.voltage(t) - 1.65)
        noisy = adc(v) + self.rng.normal(0, 6, len(t))
        return np.clip(np.round(noisy), 0, 4095).astype(int)

    def burst(self, rate, count):
        self.asked += 1
        t = self.rng.uniform(0, 1) + np.arange(count) / rate
        stride = max(1, round(rate / self.fastest))
        t = t[(np.arange(count) // stride) * stride]
        first = np.r_[True, np.diff(t) > 0]
        values = self.convert(t[first], 1 - self.droop * (rate >= 1_000_000))
        values = values[np.cumsum(first) - 1]
        keep = 2 if rate < 20_000 else 1
        if keep == 1:
            values = burst.swap_pairs(values)
        data = frame(values, rate, self.seq, keep=keep)
        self.seq += 1
        if self.asked in self.lose:
            data = data[:-1] + bytes([data[-1] ^ 1])
        return data

    def live(self):
        t = self.clock + np.arange(128) / 10_000
        self.clock += 128 / 10_000
        self.live_seq = (self.live_seq + 1) % 65536
        return packet(self.live_seq, self.convert(t))


class ScopePort:
    in_waiting = 4096

    def __init__(self, bench):
        self.bench, self.queue = bench, b"boot text\n"

    def reset_input_buffer(self):
        self.queue = b""

    def write(self, data):
        rate, count, _ = map(int, data[1:].split())
        self.queue += self.bench.burst(rate, count)

    def read(self, size):
        if not self.queue:
            self.queue = self.bench.live()
        data, self.queue = self.queue[:size], self.queue[size:]
        return data

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


class GenPort(ScopePort):
    def write(self, data):
        if data.startswith(b"SET"):
            self.bench.settings = tuple(map(int, data.split()[1:]))
        self.queue += b"GEN1 %d %d %d %d\n" % self.bench.settings

    def read(self, size):
        data, self.queue = self.queue, b""
        return data


class FormatTests(unittest.TestCase):
    def test_header_size_matches_firmware(self):
        self.assertEqual(burst.HEADER.size, 32)

    def test_burst_between_live_frames_byte_by_byte(self):
        s = scope.Samples()
        values = np.arange(4096) % 4096
        data = packet(7, [9]*128) + frame(values, 500_000, seq=3, micros=8200) + packet(9, [5]*128)
        for b in data:
            s.feed(bytes([b]))
        self.assertEqual(s.burst.sequence, 3)
        self.assertAlmostEqual(s.burst.rate, 4096 / 8200e-6)
        np.testing.assert_array_equal(s.burst.raw, values)
        np.testing.assert_array_equal(s.burst.counts[:4], [1, 0, 3, 2])
        # The pause is expected, so it restarts the history without counting a gap.
        self.assertEqual(s.gaps, 0)
        self.assertEqual(list(s.values), [5]*128)

    def test_damaged_burst_is_dropped_and_stream_recovers(self):
        s = scope.Samples()
        data = bytearray(frame([100]*4096))
        data[500] ^= 4
        s.feed(data + packet(1, [8]*128))
        self.assertIsNone(s.burst)
        self.assertEqual(list(s.values), [8]*128)

    def test_failed_and_thinned_bursts(self):
        result, _ = burst.parse(frame([], flags=8, micros=0))
        self.assertEqual(result.problems, ["converter did not start"])
        result, _ = burst.parse(frame([1, 2, 3, 4], 10_000, keep=2))
        self.assertEqual(result.rate, 10_000)
        self.assertEqual(list(result.counts), [1, 2, 3, 4])


class MeasureTests(unittest.TestCase):
    def test_sine_fit_on_two_cycles(self):
        for rate in burst.RATES:
            t = np.arange(4096) / rate
            fit = burst.fit_sine(1.65 + 0.9*np.sin(2*np.pi*1001*t + 1), rate, 1000)
            self.assertAlmostEqual(fit.rms, 0.9 / np.sqrt(2), 6)
            self.assertAlmostEqual(fit.hz, 1001, 3)
            self.assertLess(fit.residual, 1e-6)

    def test_new_reading_fraction(self):
        rng = np.random.default_rng(2)
        for n in (1, 2, 5):
            values = np.repeat(np.round(rng.normal(2000, 6, 4096)), n)[:4096]
            self.assertAlmostEqual(burst.new_reading_fraction(values), 1 / n, delta=0.04)
        self.assertIsNone(burst.new_reading_fraction(np.full(4096, 2000)))

    def test_pair_order(self):
        values = np.round(2000 + 1200*np.sin(2*np.pi*1000*np.arange(4096)/100_000)).astype(int)
        self.assertFalse(burst.pairs_look_reversed(values))
        self.assertTrue(burst.pairs_look_reversed(burst.swap_pairs(values)))


class Stage1Tests(unittest.TestCase):
    def run_main(self, bench, *extra):
        ports = {"G": GenPort(bench), "S": ScopePort(bench)}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name) / "run"
        text = io.StringIO()
        with patch.object(stage1.serial, "Serial", lambda name, *a, **k: ports[name]), \
                patch.object(stage1.time, "sleep"), contextlib.redirect_stdout(text):
            code = stage1.main(["--scope", "S", "--gen", "G", "--out", str(self.out), *extra])
        with open(f"{self.out}.csv", encoding="utf-8-sig") as f:
            return code, text.getvalue(), list(csv.DictReader(f))

    def test_full_run(self):
        bench = Bench(droop=0.05)
        code, text, rows = self.run_main(bench, "--steady", "5", "--repeats", "2")
        self.assertEqual(code, 0, text)
        self.assertIn("Highest rate within 2%: 500 kS/s", text)
        self.assertNotIn("PAIRS_REVERSED", text)
        errors = [float(r["Error vs 10 kS/s %"]) for r in rows]
        # The DAC's 50 us steps lower the fast readings by 0.41%.
        for error, expected in zip(errors, (0, -0.41, -0.41, -5.39, -5.39)):
            self.assertAlmostEqual(error, expected, delta=0.15)
        self.assertAlmostEqual(float(rows[4]["New readings per s"]), 2e6 / 7, delta=2e4)
        self.assertEqual(rows[0]["New readings per s"], "")
        self.assertEqual(bench.settings, (1, 25, 1000, 1500))
        self.assertTrue(Path(f"{self.out}.repeat.csv").exists())
        self.assertIn(str(Path(f"{self.out}.png").resolve()), text)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            stage1.main(["--out", str(self.out)])

    def test_live_capture_ignores_older_samples(self):
        bench = Bench()
        port = ScopePort(bench)
        rx = stage1.Receiver(port)
        bench.settings = stage1.STEADY
        port.queue = b"".join(bench.live() for _ in range(12))  # 0.15 s of the old signal
        bench.settings = (0, 900, 2000, 1650)
        self.assertAlmostEqual(rx.live(900)[1], 0.7071, delta=0.008)

    def test_lost_burst_fails(self):
        bench = Bench(lose=[7])
        clock = iter(np.arange(0, 1e6, 0.02))
        with patch.object(stage1.time, "monotonic", lambda: next(clock)):
            code, text, rows = self.run_main(bench, "--bursts", "3", "--steady", "1", "--repeats", "0")
        self.assertEqual(code, 1)
        self.assertIn("1 lost or faulty of 15", text)
        self.assertEqual(rows[1]["Lost or faulty bursts"], "1")


class WindowTests(unittest.TestCase):
    def test_capture_and_failure(self):
        app = scope.W.QApplication.instance() or scope.W.QApplication([])
        window = scope.Scope()
        panel = window.burst_window
        panel.capture()
        self.assertIn("Connect SCOPE", panel.note.text())
        window.device = Mock()
        panel.capture()
        window.device.write.assert_called_once_with(b"B100000 4096 0\n")
        window.samples.feed(frame([2000, 2100]*2048))
        panel.poll()
        self.assertIn("4,096 samples at 100,000 S/s", panel.note.text())
        self.assertTrue(panel.save_button.isEnabled())
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "b.csv")
            with patch.object(scope.W.QFileDialog, "getSaveFileName", return_value=(path, "")):
                panel.save()
            self.assertEqual(len(Path(path).read_text(encoding="utf-8-sig").splitlines()), 4097)
        panel.capture()
        window.samples.feed(frame([], flags=8, micros=0))
        panel.poll()
        self.assertIn("converter did not start", panel.note.text())
        panel.capture()
        panel.deadline = 0
        panel.poll()
        self.assertIn("No burst received", panel.note.text())
        self.assertFalse(panel.tick.isActive())
        window.device = None
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
