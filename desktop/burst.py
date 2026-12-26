"""Burst frames from Receiver.ino, and the measurements made on them.

No Qt or serial port here, so the tests and stage1.py can use it directly.
"""
from dataclasses import dataclass
import struct
import zlib

import numpy as np

MAGIC = b"SCB1"
# Matches BurstHeader in firmware/Receiver/Receiver.ino.
HEADER = struct.Struct("<4sHHIIIIHHHH")
MAX_COUNT = 8192
RATES = (10_000, 100_000, 500_000, 1_000_000, 2_000_000)
FLAGS = {
    1: "burst memory overflowed",
    2: "interrupt was late, samples may be missing",
    4: "samples came from the wrong pin",
    8: "converter did not start",
    16: "receiver refused the request",
}
# The ESP32's DMA stores each pair of 16-bit readings with the later one first.
# stage1.py checks this against a real 1 kHz sine.
PAIRS_REVERSED = True


def request(rate, count=4096, divider=0):
    return b"B%d %d %d\n" % (rate, count, divider)


@dataclass
class Burst:
    sequence: int
    flags: int
    requested: int
    rate: float         # Measured by the ESP32's own timer, in samples per second.
    keep: int
    divider: int
    starts: int
    longest_gap_us: int
    raw: np.ndarray     # ADC counts in DMA order.

    @property
    def counts(self):
        """ADC counts in time order. Thinned bursts hold no pairs to swap."""
        if self.keep > 1 or not PAIRS_REVERSED:
            return self.raw
        return swap_pairs(self.raw)

    @property
    def problems(self):
        return [text for bit, text in FLAGS.items() if self.flags & bit]


def swap_pairs(values):
    return values.reshape(-1, 2)[:, ::-1].ravel()


def parse(buffer):
    """Read one frame at the start of buffer.

    Returns (burst, bytes used). (None, 0) means more bytes are needed and
    (None, 1) means this is not a valid frame.
    """
    if len(buffer) < HEADER.size:
        return None, 0
    (magic, sequence, flags, requested, count, conversions, micros,
     keep, divider, starts, gap) = HEADER.unpack_from(buffer)
    if magic != MAGIC or count > MAX_COUNT or count % 2:
        return None, 1
    end = HEADER.size + 2 * count
    if len(buffer) < end + 4:
        return None, 0
    body = bytes(buffer[:end])
    if zlib.crc32(body[4:]) != int.from_bytes(buffer[end:end+4], "little"):
        return None, 1
    rate = conversions / keep / micros * 1e6 if micros and keep else float(requested)
    samples = np.frombuffer(body, dtype="<u2", offset=HEADER.size)
    return Burst(sequence, flags, requested, rate, keep, divider, starts, gap, samples), end + 4


@dataclass
class SineFit:
    hz: float
    rms: float
    offset: float
    residual: float  # RMS of everything that is not the sine.


def fit_sine(values, rate, hz):
    """Least-squares sine near hz. Works on a burst holding only two cycles."""
    y = np.asarray(values, dtype=float)
    t = np.arange(len(y)) / rate
    if len(y) < 16 or t[-1] * hz < 1:
        return None
    f = hz
    for _ in range(8):
        phase = 2 * np.pi * f * t
        c, s = np.cos(phase), np.sin(phase)
        a, b, offset = np.linalg.lstsq(np.column_stack((c, s, np.ones_like(t))), y, rcond=None)[0]
        slope = 2 * np.pi * t * (b * c - a * s)
        step = np.linalg.lstsq(np.column_stack((c, s, np.ones_like(t), slope)), y, rcond=None)[0][3]
        f += step
        if not 0.9 * hz < f < 1.1 * hz:
            return None
        if abs(step) < 1e-6 * hz:
            break
    phase = 2 * np.pi * f * t
    model = np.column_stack((np.cos(phase), np.sin(phase), np.ones_like(t)))
    (a, b, offset), *_ = np.linalg.lstsq(model, y, rcond=None)
    residual = y - model @ (a, b, offset)
    return SineFit(f, float(np.hypot(a, b) / np.sqrt(2)), float(offset),
                   float(np.sqrt(np.mean(residual**2))))


def new_reading_fraction(counts):
    """Share of samples that are new conversions, from a burst of a steady voltage.

    If the converter cannot keep up, the DMA stores the same reading again.
    Noise makes some neighbours equal by chance, so compare them with samples
    far apart. Returns None if the noise is too small to tell.
    """
    x = np.asarray(counts, dtype=int)
    if len(x) < 256:
        return None
    chance = np.mean([np.mean(x[lag:] == x[:-lag]) for lag in range(64, 96)])
    if chance > 0.8:
        return None
    repeated = (np.mean(x[1:] == x[:-1]) - chance) / (1 - chance)
    return float(np.clip(1 - repeated, 0, 1))


def pairs_look_reversed(raw):
    """True if swapping neighbours makes the trace smoother. Needs a sine."""
    x = np.asarray(raw, dtype=int)
    return bool(np.abs(np.diff(swap_pairs(x))).sum() < np.abs(np.diff(x)).sum())
