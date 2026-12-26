"""The stage 3 measurements and test script, against a simulated generator and receiver."""
import contextlib
import csv
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop"))
import numpy as np
import burst
import scope
import stage3
from test_burst import adc

QUIET = dict(say=lambda *_: None)


class Bench:
    """Both boards: a ladder, a 1 MHz output filter, and a noisy receiver on its own clock."""
    def __init__(self, weights=None, drift=30e-6, vpp=2.0, centre=1.65, bandwidth=900e3, bump=None):
        self.rng = np.random.default_rng(3)
        self.weights = np.array(weights or [2 ** i for i in range(8)], dtype=float)
        self.drift, self.vpp, self.centre, self.bandwidth = drift, vpp, centre, bandwidth
        self.bump = bump           # A voltage where the receiver's converter misreads.
        self.shape, self.hz, self.code = 0, 1000, None
        self.lie = None            # Play another shape than the one asked for.
        self.original = (0, 1000)
        self.set = []

    # Generator
    def play(self, shape, hz):
        self.set.append((shape, hz))
        self.shape, self.hz, self.code = shape, hz, None
        return hz * 1.00005

    def hold(self, code):
        self.code = code

    # Receiver
    def burst(self, rate, count, divider):
        true_rate = rate * (1 + self.drift)
        t = self.rng.uniform(0, 1) + np.arange(count) / true_rate
        if self.code is None:
            hz = self.hz * 1.00005
            shape = self.shape if self.lie is None else self.lie
            wave = stage3.ideal(shape, t * hz % 1, hz, self.bandwidth)
            if shape == 0:
                wave = wave * 2 ** (-0.5 * (hz / self.bandwidth) ** 2)
            level = np.round(127.5 + 127.5 * np.clip(wave, -1, 1)) / 127.5 - 1
        else:
            bits = self.code >> np.arange(8) & 1
            level = np.full(count, 2 * (self.weights @ bits) / self.weights.sum() - 1)
        volts = self.centre + self.vpp / 2 * level
        if self.bump:
            volts = volts - 0.02 * (volts > self.bump)
        counts = np.clip(np.round(adc(volts) + self.rng.normal(0, 2, count)), 0, 4095).astype("<u2")
        # The receiver times itself with its own clock, to the microsecond.
        micros = round(count / rate * 1e6) + int(self.rng.integers(-1, 2))
        return burst.Burst(0, 0, rate, count / micros * 1e6, 1, divider, 1, 0, burst.swap_pairs(counts))


class Measurements(unittest.TestCase):
    def test_every_frequency_has_a_capture_that_covers_the_wave(self):
        for hz in {*stage3.SINE_HZ, *stage3.SHAPE_HZ}:
            rate, count, _ = stage3.choose_capture(hz)
            self.assertLess(stage3.widest_gap(hz, rate, count), 0.01, hz)

    def test_finds_sines_faster_than_the_converter(self):
        bench = Bench()
        for hz in stage3.SINE_HZ:
            row = stage3.measure_sine(bench, hz, bench.play(0, hz))
            self.assertLess(abs(row["read"] / row["played"] - 1), 5e-4, hz)
            self.assertLess(row["leftover"], 2, hz)
            expected = 1 / np.sqrt(2) * 2 ** (-0.5 * (hz / bench.bandwidth) ** 2)
            self.assertAlmostEqual(row["rms"], expected, delta=0.01 * expected, msg=str(hz))

    def test_tells_the_shapes_apart(self):
        bench = Bench()
        for hz in stage3.SHAPE_HZ:
            for shape in range(4):
                row = stage3.measure_shape(bench, shape, hz, bench.play(shape, hz))
                self.assertEqual(stage3.shape_problems(row), [], (shape, hz, row["leftover"]))
                self.assertAlmostEqual(row["vpp"], 2, delta=0.06, msg=str((shape, hz)))

    def test_a_wrong_shape_is_reported(self):
        bench = Bench()
        bench.lie = 3
        row = stage3.measure_shape(bench, 1, 1000, bench.play(1, 1000))
        self.assertEqual(stage3.shape_problems(row), ["looks like a sawtooth"])

    def test_noise_is_not_a_sine(self):
        bench = Bench(vpp=0)
        row = stage3.measure_sine(bench, 500_000, bench.play(0, 500_000))
        self.assertTrue(stage3.sine_problems(row, 0.7))


class Ladder(unittest.TestCase):
    def test_good_ladder_rises_at_every_step(self):
        self.assertEqual(stage3.stuck_steps(stage3.measure_steps(*[Bench()] * 2, **QUIET)), [])

    def test_a_wrong_resistor_is_found_and_named(self):
        bench = Bench([1, 2, 4, 8, 16, 32, 64, 120])
        stuck = stage3.stuck_steps(stage3.measure_steps(bench, bench, **QUIET))
        self.assertEqual(stuck, [128])
        self.assertIn("D7", stage3.fault_hint(128))
        self.assertIn("D3", stage3.fault_hint(8))

    def test_receiver_faults_disappear_when_the_offset_moves(self):
        first = Bench(bump=1.7)
        second = Bench(bump=1.7, centre=1.7)
        runs = [stage3.measure_steps(b, b, **QUIET) for b in (first, second)]
        self.assertTrue(stage3.stuck_steps(runs[0]))
        self.assertTrue(stage3.stuck_steps(runs[1]))
        self.assertEqual(stage3.stuck_steps(*runs), [])

    def test_multimeter_check(self):
        full = 3.3
        right = [full * 255 / 256] + [full / 2 ** (8 - b) for b in range(7, -1, -1)]
        wrong = list(right)
        wrong[3] += 0.05    # D5.
        for readings, good in ((right, True), (wrong, False)):
            answers, said = iter(["oops", *(f"{v:.3f} V" for v in readings)]), []
            self.assertEqual(stage3.ladder_check(Bench(), lambda _: next(answers), said.append), good)
        self.assertIn("D5", said[-1])


class FullTest(unittest.TestCase):
    def test_run_report_and_files(self):
        bench = Bench()
        with patch.object(stage3.time, "sleep"):
            result = stage3.run(bench, bench, **QUIET)
        said = []
        self.assertTrue(stage3.report(*result, said.append), "\n".join(said))
        with tempfile.TemporaryDirectory() as folder:
            prefix = str(Path(folder) / "trial")
            stage3.save(prefix, *result)
            stage3.plot(*result, prefix + ".png")
            with open(prefix + ".csv", encoding="utf-8-sig") as file:
                rows = list(csv.DictReader(file))
            self.assertEqual(len(rows), len(stage3.SINE_HZ))
            self.assertEqual({r["Problems"] for r in rows}, {""})
            self.assertGreater((Path(folder) / "trial.png").stat().st_size, 10_000)

    def test_a_dead_output_fails_without_crashing(self):
        bench = Bench()
        runs, _, _ = [np.linspace(0.65, 2.65, 256)], None, None
        bench.burst = lambda *_: None
        sines = [stage3.measure_sine(bench, hz, hz) for hz in stage3.SINE_HZ]
        shapes = [stage3.measure_shape(bench, s, 100_000, 100_000) for s in range(4)]
        self.assertFalse(stage3.report(runs, sines, shapes, lambda *_: None))

    def test_refuses_to_start_with_the_trimmers_wrong(self):
        for wrong in (dict(vpp=3.0), dict(centre=1.0), dict(vpp=0.0)):
            with self.assertRaisesRegex(stage3.TestError, "--adjust"):
                stage3.run(Bench(**wrong), Bench(**wrong), **QUIET)

    def test_adjust_gives_the_right_direction(self):
        self.assertEqual(stage3.advice(0.65, 2.65), "good")
        self.assertEqual(stage3.advice(0.4, 2.9), "LEVEL down")
        self.assertEqual(stage3.advice(0.3, 1.3), "LEVEL up, OFFSET up")
        self.assertIn("no wave", stage3.advice(1.65, 1.66))


class Port:
    """A serial port with a scripted generator board behind it."""
    def __init__(self, replies):
        self.replies, self.waiting = replies, b""

    @property
    def in_waiting(self):
        return len(self.waiting)

    def write(self, data):
        self.waiting += self.replies.get(data.decode().strip(), "ERR Unknown command\r\n").encode()

    def read(self, size):
        out, self.waiting = self.waiting[:size], self.waiting[size:]
        return out


class Commands(unittest.TestCase):
    def test_generator_replies(self):
        gen = stage3.Generator(Port({"GET": "boot noise\nGEN2 0 1000 1000000\n",
                                     "SET 0 9999": "GEN2 0 9999 9998750\n", "HOLD 7": "OK HOLD 7\n"}))
        self.assertEqual(gen.original, (0, 1000))
        self.assertEqual(gen.play(0, 9999), 9998.75)
        gen.hold(7)
        with self.assertRaisesRegex(stage3.TestError, "ERR"):
            gen.hold(300)

    def test_old_generator_sketch_is_named(self):
        with self.assertRaisesRegex(stage3.TestError, "Upload LadderGenerator.ino"):
            stage3.Generator(Port({"GET": "GEN1 0 20 2590 1660\n"}))

    def test_wrong_port_gives_a_message(self):
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            self.assertEqual(stage3.main(["--gen", "no-such-port", "--ladder"]), 2)
        self.assertIn("no-such-port", error.getvalue())


class App(unittest.TestCase):
    """The generator controls in scope.py with either board behind them."""
    @classmethod
    def setUpClass(cls):
        cls.app = scope.W.QApplication.instance() or scope.W.QApplication([])

    def connect(self, replies):
        panel = scope.Generator()
        self.addCleanup(panel.close_port)
        port = Port(replies)
        port.close = lambda: None
        with patch.object(scope.serial, "Serial", return_value=port):
            panel.toggle()
        panel.poll.stop()
        panel.read_reply()
        return panel, port

    def test_ladder_board_gets_the_new_range(self):
        panel, port = self.connect({"GET": "GEN2 0 1000 1000000\n", "SET 0 500000": "GEN2 0 500000 500000000\n"})
        self.assertEqual((panel.confirmed, panel.hz.maximum()), ((0, 1000), 500_000))
        self.assertTrue(panel.pp.isHidden())
        panel.hz.setValue(500_000)
        panel.apply()
        panel.read_reply()
        self.assertEqual(panel.confirmed, (0, 500_000))
        self.assertTrue(panel.send.isEnabled())
        self.assertIn("too fast for the live trace", panel.info.text())
        panel.wave.setCurrentIndex(1)
        panel.apply()
        self.assertIn("only the sine", panel.info.text())
        self.assertEqual(port.waiting, b"")

    def test_old_board_still_works(self):
        panel, _ = self.connect({"GET": "GEN1 0 20 2590 1660\n", "SET 1 100 2000 1650": "GEN1 1 100 2000 1650\n"})
        self.assertEqual((panel.confirmed, panel.hz.maximum()), ((0, 20, 2590, 1660), 1000))
        self.assertFalse(panel.pp.isHidden())
        panel.wave.setCurrentIndex(1)
        panel.hz.setValue(100)
        panel.pp.setValue(2)
        panel.dc.setValue(1.65)
        panel.apply()
        panel.read_reply()
        self.assertEqual(panel.confirmed, (1, 100, 2000, 1650))


if __name__ == "__main__":
    unittest.main()
