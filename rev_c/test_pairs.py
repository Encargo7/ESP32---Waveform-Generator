"""End-to-end desktop checks using synthetic frames and no USB devices."""
import binascii
import csv
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop"))
import numpy as np
import scope


def packet(number, words):
    magic = b"SCP2" if len(words) == 256 else b"SCP1"
    body = struct.pack("<H", number) + np.asarray(words, dtype="<u2").tobytes()
    return magic + body + struct.pack("<H", binascii.crc_hqx(body, 0xffff))


class PairTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = scope.W.QApplication.instance() or scope.W.QApplication([])

    def test_stream(self):
        s = scope.Samples()
        s.feed(b"boot\n" + packet(65534, [34]*128))
        self.assertEqual(list(s.values), [34]*128)
        frame = packet(65535, [2, 5]*128)
        for b in frame:
            s.feed(bytes([b]))
        self.assertEqual(list(s.values), [4]*128)
        self.assertEqual(list(s.first), [2]*128)
        s.feed(packet(0, [1, 2]*128))
        self.assertEqual(s.gaps, 0)
        bad = bytearray(packet(1, [3, 4]*128))
        bad[11] ^= 1
        s.feed(bad + packet(2, [5, 6]*128))
        self.assertEqual(s.gaps, 1)
        self.assertEqual(list(s.first), [5]*128)
        self.assertEqual(list(s.values), [6]*128)
        s.feed(packet(3, [7]*128))
        self.assertFalse(s.first)
        self.assertEqual(list(s.values), [7]*128)

    def setup_sweep(self, paired):
        self.window = scope.Scope()
        w = self.window
        w.device = Mock()
        w.samples.feed(packet(0, [2000]*128))
        g = w.generator
        g.device = Mock()
        g.confirmed = (1, 25, 1000, 1500)
        g.enable_inputs(True)
        d = w.sweep
        d.diagnostic.setChecked(paired)
        d.start()
        d.tick.stop()
        return d, w.samples, g

    def test_old_firmware(self):
        d, s, g = self.setup_sweep(True)
        d.deadline = 0
        d.advance()
        self.assertIsNone(d.original)
        g.device.write.assert_not_called()
        self.assertFalse(d.rows)

    def test_sweeps(self):
        for paired in (False, True):
            with self.subTest(paired=paired):
                d, s, g = self.setup_sweep(paired)
                original = g.confirmed
                seq = 1
                if paired:
                    d.advance()
                    self.window.device.write.assert_called_with(b"P")
                    s.feed(packet(seq, [2000]*256))
                    seq += 1
                    d.advance()
                for hz in (scope.PAIR_HZ if paired else scope.SWEEP_HZ):
                    self.assertEqual(g.pending, (0, hz, 2000, 1650))
                    g.confirmed, g.pending = g.pending, ()
                    d.advance()
                    d.ready = 0
                    d.advance()
                    for rep in range(3):
                        t = np.arange(63*256)/20000
                        x = np.rint(1850 + 950*np.sin(2*np.pi*hz*t + rep)).astype(int)
                        for block in x.reshape(-1, 256):
                            words = block if paired else (block[::2]+block[1::2]+1)//2
                            s.feed(packet(seq, words))
                            seq += 1
                        d.advance()
                self.assertEqual(g.pending, original)
                g.confirmed, g.pending = original, ()
                d.advance()
                self.assertIsNone(d.original)
                if paired:
                    self.window.device.write.assert_called_with(b"N")
                    self.assertEqual(len(d.details), 39)
                    self.assertAlmostEqual(float(d.rows[-1][-2]), -0.108, delta=0.006)
                else:
                    self.assertEqual(len(d.rows), 7)
                    self.window.device.write.assert_not_called()
                with tempfile.TemporaryDirectory() as folder:
                    path = Path(folder) / "test.csv"
                    with patch.object(scope.W.QFileDialog, "getSaveFileName",
                                      return_value=(str(path), "")):
                        d.save()
                    with path.open(encoding="utf-8-sig") as f:
                        rows = list(csv.DictReader(f))
                    self.assertEqual(len(rows), len(d.targets))
                    self.assertEqual(rows[-1]["Set Hz"], "1000")
                    details = path.with_suffix(".captures.csv")
                    self.assertEqual(details.exists(), paired)
                    if paired:
                        self.assertEqual(len(details.read_text().splitlines()), 40)
