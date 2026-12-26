"""The stage 2 test, against two simulated boards joined by simulated wires."""
import contextlib
import io
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))
import numpy as np
import stage2


class Link:
    """What the wires carry. Tests change these to break something."""

    def __init__(self):
        self.goes_to = {i: {i} for i in range(9)}   # Sending pin to receiving pins.
        self.levels = self.lows = 0                 # Pins the sender drives high or low.
        self.pull_ups, self.at_3v3 = set(), set()   # Receiving pins.
        self.version = 2
        self.running = None
        self.fails_from = None                      # Clock speed where bits start to flip.
        self.drops = False
        self.good_setups = stage2.SETUPS
        self.half_speed = False
        self.random = np.random.default_rng(1)

    def pins(self):
        def driven(mask, j):
            return any(mask >> i & 1 and j in to for i, to in self.goes_to.items())
        return sum(1 << j for j in range(9) if j in self.at_3v3 or driven(self.levels, j)
                   or j in self.pull_ups and not driven(self.lows, j))

    def capture(self, count, setup):
        divider, name = self.running
        table = stage2.pattern(name)
        start = self.random.integers(len(table))
        out = table[(start + np.arange(count + 1)) % len(table)]
        if self.drops:
            out = np.delete(out, count // 2)
        out = out[:count].copy()
        fast = self.fails_from and stage2.speed(divider) >= self.fails_from
        if fast or setup not in self.good_setups:
            out[::100] ^= 0x10
        rate = stage2.speed(divider) / (2 if self.half_speed else 1)
        return out, round((count + 64) / rate * 1e6)


class FakePort:
    def __init__(self, name, role, link):
        self.port, self.role, self.link = name, role, link
        self.out, self.sequence = b"boot text ", 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def reset_input_buffer(self):
        self.out = b""

    @property
    def in_waiting(self):
        return len(self.out)

    def read(self, size):
        data, self.out = self.out[:size], self.out[size:]
        return data

    def write(self, data):
        word, *rest = data.decode().split()
        numbers = [int(n) for n in rest]
        if self.role is None:
            self.out += b"GEN1 0 20 2590 1660\n"
        elif word == "ID":
            version = self.link.version if self.role == "counter" else 1
            self.out += b"LINK %s %d\r\n" % (self.role.encode(), version)
        elif word == "PINS":
            self.out += b"OK PINS %d\r\n" % self.link.pins()
        elif word == "CAP":
            samples, micros = self.link.capture(numbers[0], tuple(numbers[1:]))
            head = struct.pack("<4sHHIIIHH", b"LNK1", self.sequence, 0, len(samples),
                               len(samples) + 64, micros, *numbers[1:])
            body = head + samples.tobytes()
            self.sequence += 1
            self.out += body + struct.pack("<I", zlib.crc32(body[4:]))
        else:
            if word == "RUN":
                self.link.running = numbers[0], stage2.PATTERNS[numbers[1]]
            self.link.levels = numbers[0] if word == "SET" else 0
            self.link.lows = numbers[0] if word == "LOW" else 0
            self.out += b"OK " + data.strip() + b"\r\n"


class Checks(unittest.TestCase):
    def test_finds_missing_repeated_and_flipped_values(self):
        for name in stage2.PATTERNS:
            table = np.resize(np.roll(stage2.pattern(name), -77), 8192)
            self.assertEqual(stage2.check(table, name)[:2], (0, 0))
            flipped = table.copy()
            flipped[500] ^= 0x20
            wrong, breaks, wires = stage2.check(flipped, name)
            self.assertEqual((wrong, breaks), (1, 0))
            self.assertEqual(wires, [0, 0, 0, 0, 0, 1, 0, 0])
            for changed in (np.delete(table, 4000), np.insert(table, 4000, table[4000])):
                wrong, breaks, _ = stage2.check(changed, name)
                self.assertGreater(wrong, 3000)
                self.assertEqual(breaks, 1)
            swapped = table.reshape(-1, 2)[:, ::-1].ravel()
            self.assertGreater(stage2.check(swapped, name)[0], 0)
            self.assertTrue(stage2.pairs_swapped(swapped, name))

    def test_losing_a_whole_count_of_256_is_caught_by_the_noise_pattern(self):
        table = np.resize(stage2.pattern("noise"), 8192)
        self.assertGreater(stage2.check(np.delete(table, slice(3000, 3256)), "noise")[0], 0)

    def test_damaged_frames_are_rejected(self):
        port = FakePort("COM7", "receiver", Link())
        port.link.running = 5, "count"
        port.write(b"CAP 16 1 0\n")
        good = bytearray(port.out)
        self.assertEqual(len(stage2.parse(b"noise" + bytes(good))[1]), 16)
        good[30] ^= 1
        self.assertIsNone(stage2.parse(bytes(good)))

    def test_sketches_use_the_same_pins(self):
        for name in ("LinkCounter", "LinkReceiver"):
            text = (ROOT / "firmware" / name / f"{name}.ino").read_text(encoding="utf-8")
            block = re.search(r"PINS\[\] = \{(.*?)\}", text, re.S).group(1)
            self.assertEqual(tuple(map(int, re.findall(r"GPIO_NUM_(\d+)", block))), stage2.PINS)


class Runs(unittest.TestCase):
    def run_main(self, link, *args, roles=("counter", "receiver")):
        ports = {"COM6": FakePort("COM6", roles[0], link), "COM7": FakePort("COM7", roles[1], link)}
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(stage2.serial, "Serial", lambda name, *_, **__: ports[name]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            prefix = os.path.join(folder, "stage2")
            code = stage2.main(["--out", prefix, *args])
            files = sorted(os.listdir(folder))
        return code, out.getvalue(), files

    def test_clean_link_passes(self):
        code, text, files = self.run_main(Link())
        self.assertEqual(code, 0, text)
        self.assertIn("Pass test at 8 MHz: PASS (0 bad of 100 bursts", text)
        self.assertIn("First speed with errors: none found", text)
        self.assertEqual(files, ["stage2.bursts.csv", "stage2.csv", "stage2.png"])

    def test_short_run_does_not_claim_a_pass(self):
        code, text, _ = self.run_main(Link(), "--bursts", "2")
        self.assertEqual(code, 1)
        self.assertIn("the pass test needs 100", text)

    def test_reports_first_failing_speed_and_wire(self):
        link = Link()
        link.fails_from = 10e6
        code, text, _ = self.run_main(link, "--bursts", "3")
        self.assertIn("First speed with errors: 10 MHz", text)
        self.assertIn("most errors on GPIO18", text)

    def test_picks_a_setup_that_works(self):
        link = Link()
        link.good_setups = ((3, 1),)
        _, text, _ = self.run_main(link, "--bursts", "2")
        self.assertIn("0 bad of 2 bursts", text)
        self.assertIn("falling edge, layout 3 (1 of 4 setups clean)", text)

    def test_dropped_samples_and_wrong_clock_fail(self):
        for change, words in (("drops", "2 bad of 2"), ("half_speed", "clock speed is not what was set")):
            link = Link()
            setattr(link, change, True)
            code, text, _ = self.run_main(link, "--bursts", "2")
            self.assertEqual(code, 1)
            self.assertIn(words, text)

    def test_ports_may_be_swapped(self):
        code, text, files = self.run_main(Link(), "--check", roles=("receiver", "counter"))
        self.assertEqual((code, files), (0, []))
        self.assertIn("Sending board on COM7, capturing board on COM6", text)

    def test_wiring_faults_are_named(self):
        cases = (
            ({2: set()}, "GPIO21: does not arrive"),
            ({0: {1}, 1: {0}}, "GPIO23: arrives at receiver GPIO22 instead"),
            ({6: {6, 7}, 7: {6, 7}}, "GPIO17: also reaches GPIO16"),
        )
        for change, words in cases:
            link = Link()
            link.goes_to.update(change)
            code, text, _ = self.run_main(link, "--check")
            self.assertEqual(code, 2)
            self.assertIn(words, text)

    def test_pull_up_is_told_apart_from_3v3(self):
        link = Link()
        link.pull_ups = {5}
        code, text, _ = self.run_main(link, "--check")
        self.assertEqual(code, 0, text)
        self.assertIn("GPIO5 rests high because of a part on one of the boards", text)

        link.at_3v3 = {5}
        code, text, _ = self.run_main(link, "--check")
        self.assertEqual(code, 2)
        self.assertIn("GPIO5: stays high even when the sending board pulls it low", text)

    def test_faults_on_a_pulled_up_wire_are_still_found(self):
        for change, words in (
                ({5: set()}, "GPIO5: stays high"),
                ({4: {5}, 5: {4}}, "GPIO5: arrives at receiver GPIO18 instead"),
                ({4: {4, 5}, 5: {4, 5}}, "GPIO18: also reaches GPIO5")):
            link = Link()
            link.goes_to.update(change)
            link.pull_ups = {5}
            code, text, _ = self.run_main(link, "--check")
            self.assertEqual(code, 2)
            self.assertIn(words, text)

    def test_old_counter_sketch_is_named(self):
        link = Link()
        link.version = 1
        code, text, _ = self.run_main(link, "--check")
        self.assertEqual(code, 2)
        self.assertIn("Upload the one from this folder", text)

    def test_wrong_sketches_are_explained(self):
        with patch.object(stage2.Board, "ask", lambda board, *_: None):
            self.assertIn("not running a stage 2 sketch", self.run_main(Link())[1])
        self.assertIn("Both boards are running the counter sketch",
                      self.run_main(Link(), roles=("counter", "counter"))[1])


if __name__ == "__main__":
    unittest.main()
