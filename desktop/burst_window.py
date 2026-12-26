"""Burst window for scope.py: capture one fast burst and look at it."""
import csv
import time

import numpy as np
from PyQt6 import QtCore, QtWidgets as W
import pyqtgraph as pg

import burst


class BurstWindow(W.QDialog):
    def __init__(self, scope, volts):
        super().__init__(scope)
        self.scope = scope
        self.volts = volts
        self.shown = None
        self.setWindowTitle("ESP32  /  Burst capture")
        self.resize(900, 480)
        layout = W.QVBoxLayout(self)
        row = W.QHBoxLayout()
        layout.addLayout(row)
        self.rate = W.QComboBox()
        for rate in burst.RATES:
            self.rate.addItem(f"{rate/1000:g} kS/s" if rate < 1_000_000 else f"{rate/1e6:g} MS/s", rate)
        self.rate.setCurrentIndex(1)
        self.count = W.QComboBox()
        for count in (1024, 2048, 4096, 8192):
            self.count.addItem(f"{count:,} samples", count)
        self.count.setCurrentIndex(2)
        self.capture_button = W.QPushButton("Capture")
        self.save_button = W.QPushButton("Save CSV")
        self.save_button.setEnabled(False)
        for button, action in ((self.capture_button, self.capture), (self.save_button, self.save)):
            button.setAutoDefault(False)
            button.clicked.connect(action)
        for widget in (self.rate, self.count, self.capture_button, self.save_button):
            row.addWidget(widget)
        row.addStretch()
        self.plot = pg.PlotWidget(background="#09111c")
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.setLabel("left", "Estimated voltage (V)")
        self.plot.setLabel("bottom", "Time (ms)")
        self.plot.getAxis("bottom").enableAutoSIPrefix(False)
        self.trace = self.plot.plot(pen=pg.mkPen("#50efd2", width=1.5))
        layout.addWidget(self.plot)
        self.note = W.QLabel("Capture pauses the live trace while the burst is recorded and sent.")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.tick = QtCore.QTimer(self)
        self.tick.timeout.connect(self.poll)

    def capture(self):
        s = self.scope
        if s.device is None:
            self.note.setText("Connect SCOPE first.")
            return
        if s.sweep.original is not None:
            self.note.setText("Wait for the sine sweep to finish.")
            return
        rate, count = self.rate.currentData(), self.count.currentData()
        s.samples.burst = None
        try:
            s.device.write(burst.request(rate, count))
        except OSError as error:
            self.note.setText(f"Receiver write failed. {error}")
            return
        # Recording, serial transfer, then up to ten 0.1 s start attempts.
        self.deadline = time.monotonic() + count/rate + count*2/90_000 + 2
        self.capture_button.setEnabled(False)
        self.note.setText("Capturing…")
        self.tick.start(30)

    def poll(self):
        result = self.scope.samples.burst
        if result is None:
            if self.scope.device is None or time.monotonic() > self.deadline:
                self.finish("No burst received. Flash the current Receiver.ino and check the port.")
            return
        if not len(result.raw):
            self.finish("Burst failed: " + ", ".join(result.problems) + ".")
            return
        self.shown = result
        v = self.volts(result.counts)
        self.trace.setData(np.arange(len(v)) / result.rate * 1000, v)
        self.save_button.setEnabled(True)
        text = (f"{len(v):,} samples at {result.rate:,.0f} S/s measured    •    "
                f"Min {v.min():.3f} V    Max {v.max():.3f} V    Mean {v.mean():.3f} V    "
                f"AC RMS {v.std():.3f} V")
        if result.problems:
            text += "    •    Warning: " + ", ".join(result.problems)
        self.finish(text)

    def finish(self, message):
        self.tick.stop()
        self.capture_button.setEnabled(True)
        self.note.setText(message)

    def save(self):
        shown = self.shown
        path, _ = W.QFileDialog.getSaveFileName(self, "Save burst", "burst.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as out:
                writer = csv.writer(out)
                writer.writerow(("Time s", "ADC counts", "Volts"))
                for i, (count, v) in enumerate(zip(shown.counts, self.volts(shown.counts))):
                    writer.writerow((f"{i/shown.rate:.9f}", count, f"{v:.5f}"))
            self.note.setText(f"Saved {len(shown.raw):,} samples to {path}")
        except OSError as error:
            self.note.setText(str(error))
