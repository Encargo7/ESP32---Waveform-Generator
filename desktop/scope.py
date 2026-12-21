"""ESP32 serial scope. Install with python -m pip install pyserial numpy pyqtgraph PyQt6
Close Arduino's Serial Monitor and Plotter before connecting to the receiver.
Requires firmware/Receiver/Receiver.ino on the receiving ESP32.
"""
import sys
import binascii
import time
from collections import deque

import numpy as np
import serial
from PyQt6 import QtCore, QtWidgets as W
import pyqtgraph as pg


RATE = 10000
BLOCK = 128
MAGIC = b"SCP1"
FRAME = 8 + 2 * BLOCK
MS = 1000 / RATE


class Samples:
    """Reassemble binary frames across USB reads, including after a port reset."""
    def __init__(self):
        self.values = deque(maxlen=8192)
        self.buffer = bytearray()
        self.expected = None
        self.gaps = 0
        self.last = time.monotonic()
        self.total = 0
        self.start = None
        self.rate = 0

    def feed(self, data):
        self.buffer.extend(data)
        while len(self.buffer) >= FRAME:
            offset = self.buffer.find(MAGIC)
            if offset < 0:
                del self.buffer[:-3]
                break
            del self.buffer[:offset]
            if len(self.buffer) < FRAME:
                break
            body = self.buffer[4:FRAME-2]
            crc = int.from_bytes(self.buffer[FRAME-2:FRAME], "little")
            if binascii.crc_hqx(body, 0xffff) != crc:
                del self.buffer[:1]
                continue
            del self.buffer[:FRAME]
            seq = int.from_bytes(body[:2], "little")
            if self.expected is not None and seq != self.expected:
                self.gaps += 1
                self.values.clear()  # Never join two unrelated waveform segments.
            self.expected = (seq + 1) % 65536
            self.values.extend(np.frombuffer(body, dtype="<u2", offset=2).tolist())
            self.last = time.monotonic()
            if self.start is None:
                self.start = self.last
            else:
                self.total += BLOCK
                elapsed = self.last - self.start
                if elapsed >= 2:
                    self.rate = self.total / elapsed
                    self.start, self.total = self.last, 0


def rising_edge(y):
    """Find a recent upward midpoint crossing and its fractional sample index."""
    recent = y[-2000:]
    if len(recent) < 8:
        return None
    low, high = np.percentile(recent, [5, 95])
    if high - low < 64:
        return None
    level = (low + high) / 2
    band = (high - low) * 0.08
    # Require a swing across both sides of the threshold to reject chatter.
    above = np.flatnonzero(recent >= level + band)
    if not above.size:
        return None
    below = np.flatnonzero(recent[:above[-1]] <= level - band)
    if not below.size:
        return None
    start = below[-1]
    i = start + np.flatnonzero(recent[start:] >= level)[0]
    fraction = (level - recent[i-1]) / (recent[i] - recent[i-1])
    return len(y) - len(recent) + i - 1 + fraction, level


class Scope(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ESP32  /  Serial scope")
        self.resize(1050, 600)
        self.device = None
        self.samples = Samples()
        self.setStyleSheet("""
            QWidget {background:#0c1521; color:#d7e7fa; font: 14px 'Segoe UI';}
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
        self.connect_button.clicked.connect(self.toggle)
        self.pause = W.QPushButton("Pause")
        self.pause.setCheckable(True)
        self.pause.toggled.connect(lambda paused: self.pause.setText("Resume" if paused else "Pause"))
        reset = W.QPushButton("Reset view")
        reset.clicked.connect(self.reset)
        self.stats = W.QLabel()
        for widget in (W.QLabel("CH 1"), self.port, self.connect_button, self.pause, reset):
            row.addWidget(widget)
        row.addStretch()
        row.addWidget(self.stats)
        controls = W.QHBoxLayout()
        layout.addLayout(controls)
        self.trigger = W.QCheckBox("Rising edge trigger")
        self.trigger.setChecked(True)
        controls.addWidget(self.trigger)
        self.indicator = W.QLabel()
        controls.addWidget(self.indicator)
        controls.addStretch()
        self.plot = pg.PlotWidget(background="#09111c")
        layout.addWidget(self.plot)
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.setLabel("left", "ADC counts")
        self.plot.setLabel("bottom", "Time relative to right edge (ms, nominal)")
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.setLimits(xMin=-8191*MS, xMax=0, minXRange=10*MS)
        self.trace = self.plot.plot(pen=pg.mkPen("#50efd2", width=2))
        self.reset()
        self.status = W.QLabel("Close Arduino Serial Plotter and Monitor, then connect.")
        layout.addWidget(self.status)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.update_trace)

    def reset(self):
        self.plot.setXRange(-200, 0, padding=0)
        self.plot.setYRange(0, 4095, padding=0)

    def toggle(self):
        if self.device is not None:
            self.disconnect()
            return
        try:
            self.device = serial.Serial(self.port.text().strip(), 921600, timeout=0)
        except (OSError, ValueError) as error:
            self.status.setText(f"Cannot open port. Close other serial apps and check the port. {error}")
            return
        self.samples = Samples()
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
        y = np.asarray(self.samples.values)
        enabled = self.trigger.isChecked()
        edge = rising_edge(y) if enabled else None
        if edge is None:
            self.trace.setData(np.arange(1 - len(y), 1) * MS, y)
            self.indicator.setText("Auto • free running" if enabled else "Free running")
        else:
            position, level = edge
            # Anchor the crossing at x=0. Preserve the measured samples
            # and interpolate only the endpoint between adjacent readings.
            stop = int(np.ceil(position))
            x = np.append(np.arange(stop) - position, 0.0)
            self.trace.setData(x * MS, np.append(y[:stop], level))
            self.indicator.setText(f"Triggered ↑  {level:.0f} counts")
        recent = y[-2000:]
        self.stats.setText(f"Last {len(recent)} samples     Min {recent.min()}     "
                           f"Max {recent.max()}     Peak-to-peak {np.ptp(recent)} counts")
        rate = f"{self.samples.rate:,.0f} samples/s" if self.samples.rate else "Measuring..."
        self.status.setText(f"Received: {rate}    •    Frame gaps: {self.samples.gaps}    •    Scroll to zoom / Drag to pan")

    def closeEvent(self, event):
        self.disconnect()
        event.accept()


if __name__ == "__main__":
    app = W.QApplication(sys.argv)
    window = Scope()
    window.show()
    sys.exit(app.exec())
