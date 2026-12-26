"""ESP32 serial scope. Install with python -m pip install pyserial numpy pyqtgraph PyQt6
Close Arduino's Serial Monitor and Plotter before connecting to the receiver.
Requires firmware/Receiver/Receiver.ino on the receiving ESP32.
Optional generator controls use firmware/WaveformGenerator/WaveformGenerator.ino, or
firmware/LadderGenerator/LadderGenerator.ino with the stage 3 resistor ladder.
"""
import sys
from pathlib import Path
import csv
import binascii
import time
from collections import deque

import numpy as np
import serial
from PyQt6 import QtCore, QtWidgets as W
import pyqtgraph as pg

import burst
from burst_window import BurstWindow


RATE = 10000
BLOCK = 128
MAGIC = b"SCP1"
FRAME = 8 + 2 * BLOCK
MS = 1000 / RATE


# Bench calibration for this GPIO34 receiver only. Each row is
# (ADC minimum, ADC maximum, DMM volts). Midranges approximate sample means.
CAL = np.array([
    (210, 267, 0.317), (714, 788, 0.743), (1244, 1307, 1.169),
    (1809, 1874, 1.630), (2302, 2376, 2.040), (2833, 2909, 2.470),
    (3292, 3413, 2.800),
])
COUNTS = CAL[:, :2].mean(axis=1)
GAIN, INTERCEPT = np.polyfit(COUNTS[:-1], CAL[:-1, 2], 1)
KNEE = COUNTS[-2]
JOIN = GAIN * KNEE + INTERCEPT
UPPER_GAIN = (CAL[-1, 2] - JOIN) / (COUNTS[-1] - KNEE)


def volts(counts):
    """Continuous two-segment estimate. Flag extrapolation in the display."""
    x = np.asarray(counts, dtype=float)
    return np.where(x <= KNEE, GAIN*x + INTERCEPT, JOIN + UPPER_GAIN*(x-KNEE))


class Samples:
    """Reassemble binary frames across USB reads, including after a port reset."""
    def __init__(self):
        self.values = deque(maxlen=8192)
        self.first = deque(maxlen=8192)
        self.paired = None
        self.buffer = bytearray()
        self.expected = None
        self.gaps = 0
        self.last = time.monotonic()
        self.received = 0
        self.total = 0
        self.start = None
        self.rate = 0
        self.burst = None  # Latest burst frame, for the burst window and stage1.py.

    def take_burst(self):
        """Consume a burst at the start of the buffer. False if it is incomplete."""
        result, used = burst.parse(self.buffer)
        if not used:
            return False
        del self.buffer[:used]
        if result is not None:
            self.burst = result
            # The live stream paused for the burst, so start a new history.
            self.values.clear()
            self.first.clear()
            self.expected = self.start = None
            self.last = time.monotonic()
        return True

    def feed(self, data):
        self.buffer.extend(data)
        while len(self.buffer) >= burst.HEADER.size:
            offset = self.buffer.find(b"SC")
            if offset < 0:
                del self.buffer[:-1]
                break
            del self.buffer[:offset]
            if len(self.buffer) < 4:
                break
            magic = self.buffer[:4]
            if magic == burst.MAGIC:
                if not self.take_burst():
                    break
                continue
            if magic not in (MAGIC, b"SCP2"):
                del self.buffer[:1]
                continue
            paired = magic == b"SCP2"
            length = FRAME + (2 * BLOCK if paired else 0)
            if len(self.buffer) < length:
                break
            body = self.buffer[4:length-2]
            crc = int.from_bytes(self.buffer[length-2:length], "little")
            if binascii.crc_hqx(body, 0xffff) != crc:
                del self.buffer[:1]
                continue
            del self.buffer[:length]
            seq = int.from_bytes(body[:2], "little")
            gap = self.expected is not None and seq != self.expected
            if gap:
                self.gaps += 1
            if gap or self.paired != paired:
                self.values.clear()
                self.first.clear()
            self.paired = paired
            self.received += BLOCK
            self.expected = (seq + 1) % 65536
            words = np.frombuffer(body, dtype="<u2", offset=2)
            if paired:
                self.first.extend(words[::2].tolist())
                words = (words[::2] + words[1::2] + 1) // 2
            self.values.extend(words.tolist())
            self.last = time.monotonic()
            if self.start is None:
                self.start = self.last
            else:
                self.total += BLOCK
                elapsed = self.last - self.start
                if elapsed >= 2:
                    self.rate = self.total / elapsed
                    self.start, self.total = self.last, 0


def crossings(signal, level, band):
    """Interpolate threshold crossings confirmed by a swing through both bands."""
    outside = np.flatnonzero(np.abs(signal - level) >= band)
    high = signal[outside] >= level
    transitions = outside[1:][high[1:] != high[:-1]]
    if not transitions.size:
        return np.array([]), np.array([])
    above = signal >= level
    changes = np.flatnonzero(above[1:] != above[:-1]) + 1
    i = changes[np.searchsorted(changes, transitions, side="right") - 1]
    position = i - 1 + (level - signal[i-1]) / (signal[i] - signal[i-1])
    return position[above[i]], position[~above[i]]


def rising_edge(y, manual=None):
    recent = y[-4000:].astype(float) if len(y) >= 4000 else y[-2000:].astype(float)
    low, high = np.percentile(recent, [5, 95])
    if high - low < 64:
        return None
    level = (low + high) / 2 if manual is None else manual
    margin = min(high - level, level - low)
    if margin < 4:
        return None
    up, _ = crossings(recent, level, min(0.08 * (high-low), margin * 0.75))
    if up.size:
        return len(y) - len(recent) + up[-1], level
    return None


def measurements(v):
    """Use complete cycles if stable. Duty is time above the waveform midpoint."""
    window = v[-2000:]
    timing = None
    low, high = np.percentile(v, [2, 98])
    if high - low >= 0.05:
        up, down = crossings(v, (low+high)/2, (high-low)*0.08)
        if len(up) >= 3:
            periods = np.diff(up)
            period = periods.mean()
            falls = down[(down > up[0]) & (down < up[-1])]
            if (period >= 8 and len(falls) == len(periods)
                    and np.max(np.abs(periods - period)) <= max(1.5, period*0.08)):
                duty = 100 * np.sum(falls - up[:-1]) / (up[-1] - up[0])
                timing = RATE / period, period * MS, duty
                window = v[int(np.ceil(up[0])):int(np.ceil(up[-1]))]
    dc = window.mean()
    return timing, dc, np.sqrt(np.mean(window**2)), window.std()


# 0.8 s of uninterrupted ADC samples. Padding gives a denser plot, not
# extra resolving power. Spectral amplitudes are in volts, even in ADC view.
FFT_N = 8000
FFT_PAD = 4 * FFT_N
FFT_HZ = np.fft.rfftfreq(FFT_PAD, 1 / RATE)
FFT_T = np.arange(FFT_N) / RATE
HANN = np.hanning(FFT_N + 1)[:-1]


def spectrum(v, timing):
    """Single-sided tone amplitudes and band-limited THD relative to H1."""
    segment = v[-FFT_N:]
    windowed = (segment - segment.mean()) * HANN
    scale = np.sqrt(2) / HANN.sum()
    amplitude = np.abs(np.fft.rfft(windowed, n=FFT_PAD)) * scale
    amplitude[[0, -1]] /= np.sqrt(2)
    if timing is None:
        return amplitude, None
    # Require a stable period and refine the local peak near its frequency.
    k = round(timing[0] * FFT_PAD / RATE)
    if k < 15 or k >= len(amplitude) - 3:
        return amplitude, None
    k += int(np.argmax(amplitude[k-2:k+3])) - 2
    left, center, right = amplitude[k-1:k+2]
    if center < 0.01 or center < max(left, right) or 2*center <= left+right:
        return amplitude, None
    delta = 0.5 * (right-left) / (2*center-left-right)
    f0 = (k + delta) * RATE / FFT_PAD
    # Keep harmonic main lobes clear of Nyquist. Evaluate at fractional
    # frequencies instead of rounding each harmonic to its nearest FFT bin.
    orders = np.arange(1, 11)
    tones = f0 * orders[f0 * orders < RATE/2 - 2*RATE/FFT_N]
    if len(tones) < 2:
        return amplitude, None
    levels = np.array([abs(np.sum(windowed * np.exp(-2j*np.pi*f*FFT_T))) * scale
                       for f in tones])
    thd = 100 * np.linalg.norm(levels[1:]) / levels[0]
    return amplitude, (tones, levels, thd)


class SpectrumPanel(W.QWidget):
    def __init__(self):
        super().__init__()
        self.last = 0
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = W.QHBoxLayout()
        layout.addLayout(bar)
        self.span = W.QComboBox()
        self.span.addItems(["0–200 Hz", "0–1 kHz", "0–5 kHz"])
        self.summary = W.QLabel()
        self.summary.setToolTip("THD = RMS of included harmonics divided by fundamental RMS. "
                                "Includes distortion from the generator and receiver.")
        bar.addWidget(self.span)
        bar.addWidget(self.summary)
        bar.addStretch()
        caption = W.QLabel("Hann  •  8,000 samples  •  DC removed")
        caption.setStyleSheet("color:#9bb1c9")
        bar.addWidget(caption)
        self.graph = pg.PlotWidget(background="#09111c")
        layout.addWidget(self.graph)
        self.graph.setMinimumHeight(145)
        self.graph.showGrid(x=True, y=True, alpha=0.25)
        self.graph.getAxis("left").enableAutoSIPrefix(False)
        self.graph.getAxis("bottom").enableAutoSIPrefix(False)
        self.graph.setLabel("left", "Tone RMS (V)")
        self.graph.setLabel("bottom", "Frequency (Hz)")
        self.graph.setLimits(xMin=0, xMax=RATE/2, minXRange=10)
        self.graph.setMouseEnabled(x=True, y=False)
        self.curve = self.graph.plot(pen=pg.mkPen("#ffc46b", width=1.6),
                                     fillLevel=0, brush=(240, 158, 50, 40))
        self.markers = self.graph.plot(pen=None, symbol='o', symbolSize=6,
                                       symbolBrush="#fff1bd", symbolPen=None)
        self.span.currentIndexChanged.connect(self.reset)
        self.reset()
        self.clear()

    def reset(self):
        self.graph.setXRange(0, (200, 1000, 5000)[self.span.currentIndex()], padding=0)

    def clear(self):
        self.last = 0
        self.curve.clear()
        self.markers.clear()
        self.summary.setText("Waiting for 0.8 s of continuous data")

    def display(self, v, timing):
        if len(v) < FFT_N:
            self.clear()
            return
        if time.monotonic() - self.last < 0.1:
            return
        self.last = time.monotonic()
        amplitudes, result = spectrum(v, timing)
        self.curve.setData(FFT_HZ, amplitudes)
        self.graph.setYRange(0, max(0.01, float(amplitudes.max()) * 1.14), padding=0)
        if result is None:
            self.markers.clear()
            self.summary.setText("THD —   •   No stable fundamental")
            return
        tones, levels, distortion = result
        visible = levels >= levels[0] * 0.01
        self.markers.setData(tones[visible], levels[visible])
        self.summary.setText(f"H1   {tones[0]:.2f} Hz    {levels[0]:.3f} V RMS      "
                             f"THD (H2–H{len(tones)})   {distortion:.2f}%")


class Generator(W.QWidget):
    """Independent serial connection. Closing the port does not mute the DAC."""
    names = ("Sine", "Square", "Triangle", "Sawtooth")

    def __init__(self):
        super().__init__()
        self.device = None
        self.ladder = False  # True for the stage 3 board, where trimmers set the voltages.
        self.confirmed = None
        self.poll = QtCore.QTimer(self)
        self.poll.timeout.connect(self.read_reply)
        self.port = W.QLineEdit("COM6")
        self.port.setMaximumWidth(95)
        self.link = W.QPushButton("Connect")
        self.link.setMinimumWidth(115)
        self.link.clicked.connect(self.toggle)
        self.wave = W.QComboBox()
        self.wave.addItems(self.names)
        self.hz = W.QSpinBox()
        self.hz.setRange(5, 1000)
        self.hz.setValue(20)
        self.hz.setSuffix(" Hz")
        self.pp, self.dc = W.QDoubleSpinBox(), W.QDoubleSpinBox()
        for box, default in ((self.pp, 2.59), (self.dc, 1.66)):
            box.setDecimals(3)
            box.setRange(0, 3.3)
            box.setSingleStep(0.05)
            box.setValue(default)
            box.setSuffix(" V")
        self.send = W.QPushButton("Apply")
        self.send.clicked.connect(self.apply)
        self.info = W.QLabel("Connect generator board • output continues after disconnect")
        self.info.setWordWrap(True)
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 6, 0, 0)
        row, settings = W.QHBoxLayout(), W.QHBoxLayout()
        outer.addLayout(row)
        outer.addLayout(settings)
        for item in (W.QLabel("GEN"), self.port, self.link, self.info):
            row.addWidget(item)
        row.setStretch(3, 1)
        labels = W.QLabel("Amplitude (Vpp)"), W.QLabel("DC offset")
        for item in (self.wave, self.hz, labels[0], self.pp, labels[1], self.dc, self.send):
            settings.addWidget(item)
        self.voltage_controls = (*labels, self.pp, self.dc)
        self.enable_inputs(False)

    def enable_inputs(self, enabled):
        for widget in (self.wave, self.hz, self.pp, self.dc, self.send):
            widget.setEnabled(enabled)

    def set_ladder(self, ladder):
        """Offer what the connected board can do."""
        self.ladder = ladder
        self.hz.setMaximum(500_000 if ladder else 1000)
        for widget in self.voltage_controls:
            widget.setVisible(not ladder)

    def close_port(self, message="Port closed • output may still be active"):
        self.poll.stop()
        if self.device is not None:
            self.device.close()
            self.device = None
        self.port.setEnabled(True)
        self.link.setText("Connect")
        self.info.setText(message)
        self.enable_inputs(False)

    def toggle(self):
        if self.device is not None:
            self.close_port()
            return
        try:
            self.device = serial.Serial(self.port.text().strip(), 115200, timeout=0, write_timeout=0.2)
        except (OSError, ValueError) as exc:
            self.info.setText(f"Check generator port • {exc}")
            return
        self.port.setEnabled(False)
        self.link.setText("Disconnect")
        self.info.setText("Checking generator firmware…")
        self.pending = None
        self.buffer = b""
        self.deadline = time.monotonic() + 6
        self.retry = 0
        self.poll.start(50)

    def apply(self):
        if self.ladder:
            if self.wave.currentIndex() and self.hz.value() > 100_000:
                self.info.setText("Not applied • only the sine goes above 100 kHz")
                return
            self.command((self.wave.currentIndex(), self.hz.value()))
            return
        pp, dc = round(self.pp.value()*1000), round(self.dc.value()*1000)
        if pp > 2 * min(dc, 3300 - dc):
            self.info.setText("Not applied • offset ± Vpp/2 must stay within 0 to 3.3 V")
            return
        self.command((self.wave.currentIndex(), self.hz.value(), pp, dc))

    def command(self, values):
        self.pending = values
        self.enable_inputs(False)
        self.info.setText("Applying…")
        self.deadline = time.monotonic() + 3
        try:
            self.device.write(("SET " + " ".join(map(str, values)) + "\n").encode())
        except OSError as exc:
            self.close_port(str(exc))

    def read_reply(self):
        now = time.monotonic()
        if self.deadline and now >= self.deadline:
            self.close_port("No confirmation • check generator port and sketch")
            return
        try:
            if self.pending is None and now >= self.retry:
                self.device.write(b"GET\n")
                self.retry = now + 0.6
            self.buffer += self.device.read(4096)
        except OSError as exc:
            self.close_port(str(exc))
            return
        lines = self.buffer.split(b"\n")
        self.buffer = lines.pop()[-128:]
        for raw in lines:
            line = raw.decode("ascii", errors="ignore").strip()
            if line.startswith("ERR "):
                self.close_port(line)
                return
            parts = line.split()
            if (len(parts), parts[:1]) not in ((5, ["GEN1"]), (4, ["GEN2"])) or not all(v.isdigit() for v in parts[1:]):
                continue
            values = tuple(map(int, parts[1:]))
            if parts[0] == "GEN2":
                self.read_ladder(*values)
                continue
            if self.pending is not None and self.pending != values:
                continue
            wave, hz, pp, dc = values
            if not (0 <= wave < 4 and 5 <= hz <= 1000 and 0 <= pp <= 2*min(dc, 3300-dc)):
                continue
            self.set_ladder(False)
            self.confirm(values)
            self.pp.setValue(pp/1000)
            self.dc.setValue(dc/1000)
            self.info.setText(f"Set • {self.names[wave]}   {hz} Hz   {pp/1000:g} Vpp   "
                              f"{dc/1000:g} V offset   (nominal)")

    def read_ladder(self, wave, hz, played):
        if self.pending not in (None, (wave, hz)) or not (0 <= wave < 4 and 5 <= hz <= 500_000):
            return
        self.set_ladder(True)
        self.confirm((wave, hz))
        # Half the live rate, minus some margin, is all the live trace can follow.
        hint = "   •   too fast for the live trace" if hz > RATE // 4 else ""
        self.info.setText(f"Set • {self.names[wave]}   {played/1000:,.2f} Hz   •   LEVEL and OFFSET trimmers "
                          f"set the voltages{hint}")

    def confirm(self, values):
        self.confirmed = values
        self.pending = ()
        self.deadline = 0
        self.enable_inputs(True)
        self.wave.setCurrentIndex(values[0])
        self.hz.setValue(values[1])


SWEEP_HZ = (10, 20, 50, 100, 200, 500, 1000)
PAIR_HZ = (10, 20, 50, 100, *range(200, 1001, 100))
PAIR_COLUMNS = ("First H1 RMS", "First rel dB", "Avg − first dB", "Model dB")
SWEEP_COLUMNS = ("Set Hz", "Read Hz", "H1 V RMS", "AC V RMS", "DC V", "Δ dB vs 10 Hz", "THD H2–4 %")


def sweep_point(counts, target):
    """One continuous 0.8 s record. Compare the same harmonics at every step."""
    v = volts(np.asarray(counts)[-FFT_N:])
    timing, dc, _, ac = measurements(v)
    _, result = spectrum(v, timing)
    if result is None:
        return None
    tones, levels, _ = result
    if len(levels) < 4 or abs(tones[0] - target) > max(0.1, target * 0.01):
        return None
    return (tones[0], levels[0], ac, dc, 100*np.linalg.norm(levels[1:4])/levels[0])


class Sweep(W.QDialog):
    """Run on the existing serial connections without blocking the UI."""
    def __init__(self, scope):
        super().__init__(scope)
        self.scope = scope
        self.gen = scope.generator
        self.original = None
        self.setWindowTitle("ESP32  /  Sine sweep")
        self.resize(900, 450)
        layout = W.QVBoxLayout(self)
        layout.addWidget(W.QLabel("Generator → receiver    •    Sine    /    2 Vpp    /    1.65 V offset    /    3 captures per frequency"))
        self.diagnostic = W.QCheckBox("Compare ADC pairs • about 36 seconds")
        layout.addWidget(self.diagnostic)
        self.table = W.QTableWidget(len(SWEEP_HZ), len(SWEEP_COLUMNS))
        self.table.setHorizontalHeaderLabels(SWEEP_COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setStyleSheet("QHeaderView::section {background:#20334a; color:#c8e5ff; padding:6px;} QTableWidget {gridline-color:#20334a;}")
        layout.addWidget(self.table)
        layout.addWidget(W.QLabel("Medians • Relative level uses the fundamental. THD includes harmonics 2–4 only."))
        self.note = W.QLabel("Start temporarily changes the generator. Normal sweep takes about 20 seconds.")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        row = W.QHBoxLayout()
        layout.addLayout(row)
        self.start_button = W.QPushButton("Start sweep")
        self.stop_button = W.QPushButton("Cancel")
        self.save_button = W.QPushButton("Save CSV")
        for button, action in ((self.start_button, self.start), (self.stop_button, self.cancel),
                               (self.save_button, self.save)):
            row.addWidget(button)
            button.setAutoDefault(False)
            button.clicked.connect(action)
        self.stop_button.setEnabled(False)
        self.save_button.setEnabled(False)
        self.tick = QtCore.QTimer(self)
        self.tick.timeout.connect(self.advance)
        self.reset_table()

    def reset_table(self):
        self.pairs = self.diagnostic.isChecked()
        self.targets = PAIR_HZ if self.pairs else SWEEP_HZ
        self.columns = SWEEP_COLUMNS + (PAIR_COLUMNS if self.pairs else ())
        self.details = []
        self.table.clearContents()
        self.table.setColumnCount(len(self.columns))
        self.table.setHorizontalHeaderLabels(self.columns)
        self.table.setRowCount(len(self.targets))
        self.table.horizontalHeader().setMinimumSectionSize(105)
        for i, hz in enumerate(self.targets):
            self.table.setItem(i, 0, W.QTableWidgetItem(str(hz)))
        self.rows = []

    def start(self):
        s, g = self.scope, self.gen
        if (s.device is None or not s.samples.values or time.monotonic()-s.samples.last > 1
                or g.device is None or not g.send.isEnabled() or g.confirmed is None):
            self.note.setText("Connect SCOPE and GEN and wait for live data and generator confirmation.")
            return
        if g.ladder:
            self.note.setText("This sweep needs WaveformGenerator.ino. For the ladder board, close the app "
                              "and run desktop/stage3.py.")
            return
        self.original = g.confirmed
        self.reset_table()
        self.diagnostic.setEnabled(False)
        self.refresh = 0
        self.start_button.setEnabled(False)
        self.save_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        for widget in (s.connect_button, s.pause, g):
            widget.setEnabled(False)
        self.tick.start(40)
        if self.pairs:
            self.phase = "pair_check"
            self.deadline = time.monotonic() + 3
            self.note.setText("Waiting for paired samples…")
        else:
            self.next_tone()

    def next_tone(self):
        self.target = self.targets[len(self.rows)]
        self.captures = []
        self.phase = "ack"
        self.note.setText(f"Setting {self.target} Hz…")
        self.deadline = time.monotonic() + 10
        self.gen.command((0, self.target, 2000, 1650))

    def advance(self):
        s, g = self.scope, self.gen
        now = time.monotonic()
        if g.device is None:
            self.finish("Generator connection lost. Check output settings manually.")
            return
        if self.phase == "restore":
            if g.pending == () and g.confirmed == self.original:
                self.finish(self.reason + " Previous settings restored.")
            elif now > self.deadline:
                self.finish("Restore unconfirmed. Check generator settings.")
            return
        if self.pairs and s.device is not None and now >= self.refresh:
            try:
                s.device.write(b"P")
            except OSError:
                self.restore("Receiver write failed.")
                return
            self.refresh = now + 1
        if self.phase == "pair_check":
            if s.device is None or now > self.deadline:
                self.finish("No paired frames. Flash the current Receiver.ino and reconnect.")
            elif s.samples.paired:
                self.next_tone()
            return
        if s.device is None or now > self.deadline:
            self.restore(f"Stopped at {self.target} Hz. Check signal, ports and frame gaps.")
            return
        if self.phase == "ack":
            if g.pending != () or g.confirmed != (0, self.target, 2000, 1650):
                return
            self.phase = "settle"
            self.ready = now + 0.25
        if self.phase == "settle":
            if now < self.ready:
                return
            self.phase = "capture"
            self.cursor = s.samples.received
            self.gaps = s.samples.gaps
        if self.gaps != s.samples.gaps:
            self.gaps = s.samples.gaps
            self.cursor = s.samples.received
            self.captures.clear()
        self.note.setText(f"{self.target} Hz    •    Capture {len(self.captures)+1} of 3")
        if s.samples.received - self.cursor < FFT_N or len(s.samples.values) < FFT_N:
            return
        self.cursor = s.samples.received
        point = sweep_point(s.samples.values, self.target)
        if point is None:
            return
        if self.pairs:
            if not s.samples.paired or len(s.samples.first) < FFT_N:
                return
            single = sweep_point(s.samples.first, self.target)
            if single is None:
                return
            point = (*point, single[1])
        self.captures.append(point)
        if len(self.captures) < 3:
            return
        medians = np.median(self.captures, axis=0)
        hz, h1, ac, dc, thd = medians[:5]
        if not self.rows:
            self.reference = h1
        relative = 20*np.log10(h1/self.reference)
        row = [str(self.target), f"{hz:.3f}", f"{h1:.5f}", f"{ac:.5f}",
               f"{dc:.5f}", f"{relative:+.3f}", f"{thd:.3f}"]
        if self.pairs:
            first = medians[5]
            if not self.rows:
                self.first_ref = first
            first_db = 20*np.log10(first/self.first_ref)
            model = 20*np.log10(np.cos(np.pi*self.target/(2*RATE)) /
                                np.cos(np.pi*self.targets[0]/(2*RATE)))
            row.extend([f"{first:.6f}", f"{first_db:+.4f}",
                        f"{relative-first_db:+.4f}", f"{model:+.4f}"])
            for number, capture in enumerate(self.captures, 1):
                self.details.append((self.target, number, capture[0], capture[1], capture[5]))
        for col, value in enumerate(row):
            self.table.setItem(len(self.rows), col, W.QTableWidgetItem(value))
        self.rows.append(row)
        if len(self.rows) == len(self.targets):
            self.restore("Sweep complete.")
        else:
            self.next_tone()

    def cancel(self):
        if self.original is not None and self.phase != "restore":
            self.restore("Sweep canceled.")

    def restore(self, reason):
        self.phase = "restore"
        self.stop_button.setEnabled(False)
        self.note.setText("Restoring generator settings…")
        self.reason = reason
        self.deadline = time.monotonic()+4
        if self.gen.device is not None:
            self.gen.command(self.original)

    def finish(self, message):
        self.tick.stop()
        self.diagnostic.setEnabled(True)
        if self.pairs and self.scope.device is not None:
            try:
                self.scope.device.write(b"N")
            except OSError:
                message += " Receiver will revert automatically."

        self.original = None
        for widget in (self.scope.connect_button, self.scope.pause, self.gen):
            widget.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.start_button.setEnabled(True)
        self.save_button.setEnabled(bool(self.rows))
        self.note.setText(message)

    def reject(self):
        if self.original is not None:
            self.cancel()
        else:
            super().reject()

    def save(self):
        path, _ = W.QFileDialog.getSaveFileName(self, "Save measurements", "esp32-sweep.csv", "CSV (*.csv)")
        if path:
            try:
                if self.details and Path(path).with_suffix(".captures.csv").exists():
                    self.note.setText("Capture file already exists. Choose a new CSV name.")
                    return
                with open(path, "w", newline="", encoding="utf-8-sig") as out:
                    writer = csv.writer(out)
                    writer.writerow((*self.columns, "Sine Vpp set", "Offset V set", "Captures per median"))
                    for row in self.rows:
                        writer.writerow([*row, 2.0, 1.65, 3])
                message = f"Saved {len(self.rows)} measurements to {path}"
                if self.details:
                    detail = Path(path).with_suffix(".captures.csv")
                    with detail.open("x", newline="", encoding="utf-8-sig") as out:
                        writer = csv.writer(out)
                        writer.writerow(("Set Hz", "Capture", "Read Hz", "Average H1 RMS", "First H1 RMS"))
                        writer.writerows(self.details)
                    message += f" and {detail.name}"
                self.note.setText(message)
            except OSError as error:
                self.note.setText(str(error))


class Scope(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ESP32  /  Scope + waveform generator")
        self.resize(1120, 730)
        self.device = None
        self.samples = Samples()
        self.setStyleSheet("""
            QWidget {background:#0c1521; color:#d7e7fa; font: 14px 'Segoe UI';}
            QComboBox, QSpinBox, QDoubleSpinBox {background:#20334a; padding:5px; color:#d7e7fa;}
            QPushButton, QLineEdit {background:#20334a; padding:7px; border-radius:5px;}
            QPushButton:hover {background:#305270;}
            QPushButton:checked {background:#984f26;}
            QLabel {color:#61e5ca; padding:4px;}
        """)
        layout = W.QVBoxLayout(self)
        row = W.QHBoxLayout()
        layout.addLayout(row)
        self.port = W.QLineEdit("COM7")
        self.port.setMaximumWidth(110)
        self.connect_button = W.QPushButton("Connect")
        self.connect_button.setMinimumWidth(115)
        self.connect_button.clicked.connect(self.toggle)
        self.pause = W.QPushButton("Pause")
        self.pause.setCheckable(True)
        self.pause.toggled.connect(self.freeze_fft)
        self.pause.toggled.connect(lambda paused: self.pause.setText("Resume" if paused else "Pause"))
        reset = W.QPushButton("Reset view")
        reset.clicked.connect(self.reset)
        self.stats = W.QLabel()
        for widget in (W.QLabel("SCOPE"), self.port, self.connect_button, self.pause, reset):
            row.addWidget(widget)
        row.addStretch()
        row.addWidget(self.stats)
        self.show_fft = W.QCheckBox("FFT spectrum")
        self.show_fft.setChecked(True)
        row.insertWidget(5, self.show_fft)
        self.generator = Generator()
        layout.addWidget(self.generator)
        self.sweep = Sweep(self)
        sweep_button = W.QPushButton("Sine sweep")
        sweep_button.clicked.connect(self.sweep.show)
        self.generator.layout().itemAt(0).layout().addWidget(sweep_button)
        self.burst_window = BurstWindow(self, volts)
        burst_button = W.QPushButton("Burst")
        burst_button.clicked.connect(self.burst_window.show)
        self.generator.layout().itemAt(0).layout().addWidget(burst_button)
        controls = W.QHBoxLayout()
        layout.addLayout(controls)
        self.trigger = W.QCheckBox("Rising edge trigger")
        self.trigger.setChecked(True)
        controls.addWidget(self.trigger)
        self.auto_level = W.QCheckBox("Auto level")
        self.auto_level.setChecked(True)
        self.level = W.QDoubleSpinBox()
        self.level.setRange(0.0, 3.3)
        self.level.setDecimals(3)
        self.level.setSingleStep(0.05)
        self.level.setValue(1.65)
        self.level.setSuffix(" V")
        self.level.setEnabled(False)
        controls.addWidget(self.auto_level)
        controls.addWidget(self.level)
        self.indicator = W.QLabel()
        controls.addWidget(self.indicator)
        self.raw = W.QCheckBox("Raw ADC counts")
        controls.addWidget(self.raw)
        self.range_note = W.QLabel()
        controls.addWidget(self.range_note)
        controls.addStretch()
        self.plot = pg.PlotWidget(background="#09111c")
        layout.addWidget(self.plot, 1)
        self.fft = SpectrumPanel()
        layout.addWidget(self.fft, 1)
        self.show_fft.toggled.connect(self.toggle_fft)
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.setLabel("left", "ADC counts")
        self.plot.setLabel("bottom", "Time relative to right edge (ms, nominal)")
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.setLimits(xMin=-8191*MS, xMax=0, minXRange=10*MS)
        self.trace = self.plot.plot(pen=pg.mkPen("#50efd2", width=2))
        self.guide = pg.InfiniteLine(angle=0, movable=False,
            pen=pg.mkPen("#f2b751", style=QtCore.Qt.PenStyle.DashLine))
        self.plot.addItem(self.guide, ignoreBounds=True)
        self.guide.hide()
        metrics = W.QHBoxLayout()
        layout.addLayout(metrics)
        self.meters = []
        for label in ("Frequency", "Period", "Duty", "DC offset", "RMS", "AC RMS"):
            column = W.QVBoxLayout()
            column.setSpacing(0)
            metrics.addLayout(column, 1)
            title = W.QLabel(label)
            title.setStyleSheet("color:#9bb1c9; padding-bottom:0px")
            column.addWidget(title)
            value = W.QLabel("—")
            value.setStyleSheet("font-size:18px; font-weight:600; padding-top:1px")
            column.addWidget(value)
            self.meters.append(value)
        self.meters[2].setToolTip("Percentage of each cycle above the signal midpoint")
        for meter in self.meters[3:]:
            meter.setToolTip("Calibrated volts over complete cycles, or the last 2000 samples without a lock")
        self.snapshot = None
        self.trigger.toggled.connect(self.trigger_changed)
        self.auto_level.toggled.connect(self.trigger_changed)
        self.level.valueChanged.connect(self.trigger_changed)
        self.raw.toggled.connect(self.units_changed)
        self.reset()
        self.status = W.QLabel("Close Arduino Serial Plotter and Monitor, then connect.")
        layout.addWidget(self.status)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.update_trace)

    def freeze_fft(self, paused):
        if paused and self.snapshot is not None and self.show_fft.isChecked():
            self.fft.last = 0
            self.render_samples(self.snapshot)

    def toggle_fft(self, enabled):
        self.fft.setVisible(enabled)
        if enabled and self.snapshot is not None:
            self.fft.last = 0
            self.render_samples(self.snapshot)

    def reset(self):
        self.fft.reset()
        self.plot.setXRange(-200, 0, padding=0)
        self.units_changed()

    def trigger_changed(self):
        self.auto_level.setEnabled(self.trigger.isChecked())
        self.level.setEnabled(self.trigger.isChecked() and not self.auto_level.isChecked())
        if self.snapshot is not None:
            self.render_samples(self.snapshot)

    def units_changed(self):
        raw = self.raw.isChecked()
        self.plot.setLabel("left", "ADC counts" if raw else "Estimated voltage (V)")
        self.plot.setYRange(0, 4095 if raw else 3.4, padding=0)
        if self.snapshot is not None:
            self.render_samples(self.snapshot)

    def toggle(self):
        if self.device is not None:
            self.disconnect()
            return
        try:
            self.device = serial.Serial(self.port.text().strip(), 921600, timeout=0, write_timeout=0.2)
        except (OSError, ValueError) as error:
            self.status.setText(f"Cannot open port. Close other serial apps and check the port. {error}")
            return
        self.samples = Samples()
        self.snapshot = None
        self.range_note.clear()
        self.guide.hide()
        for meter in self.meters:
            meter.setText("—")
        self.fft.clear()
        self.trace.clear()
        self.stats.clear()
        self.indicator.clear()
        self.pause.setChecked(False)
        self.port.setEnabled(False)
        self.connect_button.setText("Disconnect")
        self.status.setText("Waiting for binary ADC frames at 921600 baud...")
        self.timer.start(30)

    def disconnect(self):
        self.timer.stop()
        if self.device is not None:
            self.device.close()
            self.device = None
        self.port.setEnabled(True)
        self.connect_button.setText("Connect")
        self.indicator.clear()
        self.status.setText("Disconnected")

    def update_trace(self):
        try:
            data = self.device.read(16384)
        except OSError as error:
            self.disconnect()
            self.status.setText(f"Serial connection lost. {error}")
            return
        # Keep draining the port while paused so resume returns to live data.
        self.samples.feed(data)
        if self.pause.isChecked():
            self.status.setText("Paused • acquisition continues")
            return
        if time.monotonic() - self.samples.last > 2:
            self.indicator.clear()
            self.status.setText("No valid frames • check the receiver port and Receiver.ino • display held")
            return
        if not self.samples.values:
            return
        self.snapshot = np.asarray(self.samples.values)
        self.render_samples(self.snapshot)
        rate = f"{self.samples.rate:,.0f} samples/s" if self.samples.rate else "Measuring..."
        self.status.setText(f"Received: {rate}    •    Frame gaps: {self.samples.gaps}    •    Scroll to zoom / Drag to pan")

    def render_samples(self, y):
        raw = self.raw.isChecked()
        calibrated = volts(y)
        values = y if raw else calibrated
        timing, dc, rms, ac = measurements(calibrated)
        if self.show_fft.isChecked():
            self.fft.display(calibrated, timing)
        labels = ["—"] * 3
        if timing is not None:
            hz, period, duty = timing
            labels = [f"{hz:.2f} Hz", f"{period:.3f} ms", f"{duty:.1f}%"]
        labels.extend(f"{v:.3f} V" for v in (dc, rms, ac))
        for meter, text in zip(self.meters, labels):
            meter.setText(text)

        def reading(x):
            return f"{x:.1f} counts" if raw else f"{x:.3f} V"
        enabled = self.trigger.isChecked()
        manual = None
        if enabled and not self.auto_level.isChecked():
            level_v = self.level.value()
            manual = ((level_v - INTERCEPT) / GAIN if level_v <= JOIN
                      else KNEE + (level_v - JOIN) / UPPER_GAIN)
            self.guide.setValue(manual if raw else level_v)
        self.guide.setVisible(manual is not None)
        edge = rising_edge(y, manual) if enabled else None
        if edge is None:
            self.trace.setData(np.arange(1 - len(y), 1) * MS, values)
            self.indicator.setText("No crossing • free running" if enabled else "Free running")
        else:
            position, level = edge
            # Anchor the crossing at x=0. Preserve the measured samples
            # and interpolate only the endpoint between adjacent readings.
            stop = int(np.ceil(position))
            x = np.append(np.arange(stop) - position, 0.0)
            self.trace.setData(x * MS, np.append(values[:stop], level if raw else volts(level)))
            self.indicator.setText("Triggered ↑  " + reading(level if raw else volts(level)))
        recent = values[-2000:]
        self.stats.setText(f"Last {len(recent)}   Min {reading(recent.min())}   "
                           f"Max {reading(recent.max())}   Mean {reading(recent.mean())}   "
                           f"Pk-pk {reading(np.ptp(recent))}")
        outside = y.min() < COUNTS[0] or y.max() > COUNTS[-1]
        self.range_note.setText("Extrapolated outside 0.317–2.800 V" if outside and not raw else "")

    def closeEvent(self, event):
        if self.sweep.original is not None:
            self.sweep.cancel()
            event.ignore()
            return
        self.disconnect()
        self.generator.close_port()
        event.accept()


if __name__ == "__main__":
    app = W.QApplication(sys.argv)
    window = Scope()
    window.show()
    sys.exit(app.exec())
