"""Main window: serial toolbar, Zero baseline, amplitude + deviation plots."""

from __future__ import annotations

import sys
import time
from collections import deque
from typing import Deque, List, Optional, Tuple

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ir_tracking_gui_v1.serial_worker import (
    EMITTER_NAMES,
    NUM_CHANNELS,
    Sample,
    SerialWorker,
    list_serial_ports,
)


WINDOW_SEC = 30.0
PLOT_REFRESH_MS = 50  # redraw plots at ~20 Hz; samples still append immediately

EMITTER_COLORS = (
    QColor(80, 180, 255),   # E1 1 kHz
    QColor(80, 220, 120),   # E2 1.875 kHz
    QColor(240, 180, 60),   # E3 2.5 kHz
    QColor(220, 90, 90),    # E4 3.625 kHz
    QColor(200, 120, 255),  # E5 4.125 kHz
    QColor(255, 140, 80),   # E6 4.875 kHz
)
SUM_DEV_COLOR = QColor(240, 240, 250)
TOTAL_COLOR = QColor(180, 180, 200)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("IR Tracking v1 (FDM)")
        self.resize(1100, 860)

        self._worker: Optional[SerialWorker] = None
        self._t0: Optional[float] = None
        self._last_hz_time = time.monotonic()
        self._hz_count = 0
        self._rate_hz = 0.0
        self._latest_filtered: Optional[Tuple[float, ...]] = None
        self._zero: Optional[Tuple[float, ...]] = None

        self._t: Deque[float] = deque()
        self._filtered: List[Deque[float]] = [deque() for _ in range(NUM_CHANNELS)]
        self._delta: List[Deque[float]] = [deque() for _ in range(NUM_CHANNELS)]
        self._sum_delta: Deque[float] = deque()
        self._total: Deque[float] = deque()
        self._plots_dirty = False

        self._build_ui()
        self._scan_ports()

        self._plot_timer = QTimer(self)
        self._plot_timer.setInterval(PLOT_REFRESH_MS)
        self._plot_timer.timeout.connect(self._refresh_plots)

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("Port:"))
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(280)
        self.port_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        bar.addWidget(self.port_combo, stretch=1)

        self.scan_btn = QPushButton("Scan")
        self.scan_btn.clicked.connect(self._scan_ports)
        bar.addWidget(self.scan_btn)

        self.connect_btn = QPushButton("Connect")
        self.connect_btn.clicked.connect(self._toggle_connect)
        bar.addWidget(self.connect_btn)

        self.zero_btn = QPushButton("Zero")
        self.zero_btn.setEnabled(False)
        self.zero_btn.clicked.connect(self._on_zero)
        bar.addWidget(self.zero_btn)

        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet("color: #666; font-size: 16px;")
        bar.addWidget(self.status_dot)

        self.status_label = QLabel("Disconnected")
        bar.addWidget(self.status_label)
        layout.addLayout(bar)

        readout = QHBoxLayout()
        readout.setAlignment(Qt.AlignCenter)

        self.dev_block = self._readout_column("Δ SUM", "—")
        self.total_block = self._readout_column("TOTAL", "—")
        readout.addLayout(self.dev_block[0])
        readout.addSpacing(48)
        readout.addLayout(self.total_block[0])
        layout.addLayout(readout)

        pg.setConfigOptions(antialias=True, foreground="d", background="#1c1c20")

        self.amp_plot = pg.PlotWidget()
        self.amp_plot.setLabel("left", "Filtered amplitude")
        self.amp_plot.setLabel("bottom", "Time", units="s")
        self.amp_plot.showGrid(x=True, y=True, alpha=0.25)
        self.amp_plot.addLegend(offset=(10, 10))
        self.amp_plot.enableAutoRange(axis="y", enable=True)
        self.amp_plot.setXRange(0, WINDOW_SEC)
        self.amp_curves = []
        for i, name in enumerate(EMITTER_NAMES):
            curve = self.amp_plot.plot(
                pen=pg.mkPen(EMITTER_COLORS[i], width=1.8),
                name=name,
            )
            self.amp_curves.append(curve)
        layout.addWidget(self.amp_plot, stretch=3)

        self.dev_plot = pg.PlotWidget()
        self.dev_plot.setLabel("left", "Deviation from Zero")
        self.dev_plot.setLabel("bottom", "Time", units="s")
        self.dev_plot.showGrid(x=True, y=True, alpha=0.25)
        self.dev_plot.addLegend(offset=(10, 10))
        self.dev_plot.enableAutoRange(axis="y", enable=True)
        self.dev_plot.setXRange(0, WINDOW_SEC)
        self.dev_plot.addItem(pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen("#666", width=1)))
        self.dev_curves = []
        for i, name in enumerate(EMITTER_NAMES):
            curve = self.dev_plot.plot(
                pen=pg.mkPen(EMITTER_COLORS[i], width=1.4),
                name=f"Δ{i + 1}",
            )
            self.dev_curves.append(curve)
        self.sum_dev_curve = self.dev_plot.plot(
            pen=pg.mkPen(SUM_DEV_COLOR, width=2.5),
            name="ΣΔ",
        )
        layout.addWidget(self.dev_plot, stretch=3)

        self.aux_plot = pg.PlotWidget()
        self.aux_plot.setLabel("left", "Total intensity")
        self.aux_plot.setLabel("bottom", "Time", units="s")
        self.aux_plot.showGrid(x=True, y=True, alpha=0.25)
        self.aux_plot.addLegend(offset=(10, 10))
        self.aux_plot.enableAutoRange(axis="y", enable=True)
        self.aux_plot.setXRange(0, WINDOW_SEC)
        self.total_curve = self.aux_plot.plot(
            pen=pg.mkPen(TOTAL_COLOR, width=2),
            name="total",
        )
        layout.addWidget(self.aux_plot, stretch=2)

        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background-color: #1c1c20;
                color: #e8e8ec;
            }
            QComboBox, QPushButton, QLineEdit, QCheckBox {
                background-color: #2a2a30;
                border: 1px solid #444;
                padding: 6px 12px;
                border-radius: 4px;
            }
            QPushButton:hover { background-color: #35353c; }
            QPushButton:disabled { color: #666; }
            QComboBox::drop-down { border: none; }
            """
        )

    def _readout_column(self, title: str, value: str):
        col = QVBoxLayout()
        col.setAlignment(Qt.AlignCenter)
        label = QLabel(title)
        label.setAlignment(Qt.AlignCenter)
        label.setStyleSheet("color: #aaa; letter-spacing: 2px;")
        col.addWidget(label)
        value_label = QLabel(value)
        value_label.setAlignment(Qt.AlignCenter)
        font = QFont()
        font.setPointSize(40)
        font.setBold(True)
        value_label.setFont(font)
        value_label.setStyleSheet("color: #ffffff;")
        col.addWidget(value_label)
        return col, value_label

    def _scan_ports(self) -> None:
        current = self.port_combo.currentData()
        self.port_combo.clear()
        ports = list_serial_ports()
        if not ports:
            self.port_combo.addItem("(no ports found)", None)
            self.connect_btn.setEnabled(False)
            return
        for device, label in ports:
            self.port_combo.addItem(label, device)
        if current:
            idx = self.port_combo.findData(current)
            if idx >= 0:
                self.port_combo.setCurrentIndex(idx)
        self.connect_btn.setEnabled(self._worker is None)

    def _toggle_connect(self) -> None:
        if self._worker is not None:
            self._disconnect()
        else:
            self._connect()

    def _connect(self) -> None:
        device = self.port_combo.currentData()
        if not device:
            self.status_label.setText("No port selected")
            return

        self._clear_buffers()
        self._zero = None
        self._latest_filtered = None
        self.dev_block[1].setText("—")
        self.total_block[1].setText("—")
        self._worker = SerialWorker(device)
        self._worker.sample.connect(self._on_sample)
        self._worker.status.connect(self._on_status)
        self._worker.error.connect(self._on_error)
        self._worker.finished_clean.connect(self._on_worker_finished)
        self._worker.start()
        self._plot_timer.start()

        self.connect_btn.setText("Disconnect")
        self.scan_btn.setEnabled(False)
        self.port_combo.setEnabled(False)
        self.zero_btn.setEnabled(True)
        self._set_dot("#3c9")

    def _disconnect(self) -> None:
        if self._worker is None:
            return
        self._plot_timer.stop()
        self.zero_btn.setEnabled(False)
        self._worker.stop()
        self.connect_btn.setEnabled(False)
        self.status_label.setText("Disconnecting…")

    def _on_worker_finished(self) -> None:
        self._plot_timer.stop()
        self.zero_btn.setEnabled(False)
        self._worker = None
        self.connect_btn.setText("Connect")
        self.connect_btn.setEnabled(True)
        self.scan_btn.setEnabled(True)
        self.port_combo.setEnabled(True)
        self._set_dot("#666")
        text = self.status_label.text()
        if text.startswith("Disconnecting") or text.startswith("Connected"):
            self.status_label.setText("Disconnected")

    def _on_status(self, msg: str) -> None:
        rate = f"  ·  {self._rate_hz:.0f} Hz" if self._rate_hz > 0 else ""
        if msg == "Streaming":
            self.status_label.setText(f"Connected{rate}")
        else:
            self.status_label.setText(msg)

    def _on_error(self, msg: str) -> None:
        self.status_label.setText(msg)
        self._set_dot("#c44")

    def _set_dot(self, color: str) -> None:
        self.status_dot.setStyleSheet(f"color: {color}; font-size: 16px;")

    def _on_zero(self) -> None:
        if self._latest_filtered is None:
            self.status_label.setText("No sample yet — wait for data")
            return
        self._zero = self._latest_filtered
        self._clear_buffers(keep_zero=True)
        self.dev_block[1].setText("+0.0")
        self.status_label.setText(
            f"Zeroed  ·  {self._rate_hz:.0f} Hz" if self._rate_hz > 0 else "Zeroed"
        )

    def _clear_buffers(self, keep_zero: bool = False) -> None:
        self._t0 = None
        self._t.clear()
        for d in self._filtered:
            d.clear()
        for d in self._delta:
            d.clear()
        self._sum_delta.clear()
        self._total.clear()
        self._hz_count = 0
        self._rate_hz = 0.0
        self._last_hz_time = time.monotonic()
        if not keep_zero:
            self._zero = None
            self._latest_filtered = None
        for curve in self.amp_curves:
            curve.setData([], [])
        for curve in self.dev_curves:
            curve.setData([], [])
        self.sum_dev_curve.setData([], [])
        self.total_curve.setData([], [])
        self.amp_plot.setXRange(0, WINDOW_SEC, padding=0)
        self.dev_plot.setXRange(0, WINDOW_SEC, padding=0)
        self.aux_plot.setXRange(0, WINDOW_SEC, padding=0)
        self._plots_dirty = False

    def _on_sample(self, sample: Sample) -> None:
        self._latest_filtered = sample.filtered

        if self._t0 is None:
            self._t0 = sample.t_mono
        t_rel = sample.t_mono - self._t0

        self._t.append(t_rel)
        for i in range(NUM_CHANNELS):
            self._filtered[i].append(sample.filtered[i])
        self._total.append(sample.total)

        if self._zero is not None:
            deltas = tuple(
                sample.filtered[i] - self._zero[i] for i in range(NUM_CHANNELS)
            )
            sum_delta = float(sum(deltas))
            for i in range(NUM_CHANNELS):
                self._delta[i].append(deltas[i])
            self._sum_delta.append(sum_delta)
            self.dev_block[1].setText(f"{sum_delta:+.1f}")
        else:
            for i in range(NUM_CHANNELS):
                self._delta[i].append(0.0)
            self._sum_delta.append(0.0)
            self.dev_block[1].setText("—")

        self.total_block[1].setText(f"{sample.total:.1f}")

        while self._t and (t_rel - self._t[0]) > WINDOW_SEC:
            self._t.popleft()
            for d in self._filtered:
                d.popleft()
            for d in self._delta:
                d.popleft()
            self._sum_delta.popleft()
            self._total.popleft()

        self._plots_dirty = True

        self._hz_count += 1
        now = time.monotonic()
        dt = now - self._last_hz_time
        if dt >= 1.0:
            self._rate_hz = self._hz_count / dt
            self._hz_count = 0
            self._last_hz_time = now
            z = "  ·  zeroed" if self._zero is not None else ""
            self.status_label.setText(f"Connected  ·  {self._rate_hz:.0f} Hz{z}")

    def _refresh_plots(self) -> None:
        if not self._plots_dirty or not self._t:
            return
        self._plots_dirty = False

        t = np.fromiter(self._t, dtype=np.float64)
        for i, curve in enumerate(self.amp_curves):
            curve.setData(t, np.fromiter(self._filtered[i], dtype=np.float64))
        for i, curve in enumerate(self.dev_curves):
            curve.setData(t, np.fromiter(self._delta[i], dtype=np.float64))
        self.sum_dev_curve.setData(
            t, np.fromiter(self._sum_delta, dtype=np.float64)
        )
        self.total_curve.setData(t, np.fromiter(self._total, dtype=np.float64))

        t_rel = float(t[-1])
        if t_rel > WINDOW_SEC:
            self.amp_plot.setXRange(t_rel - WINDOW_SEC, t_rel, padding=0)
            self.dev_plot.setXRange(t_rel - WINDOW_SEC, t_rel, padding=0)
            self.aux_plot.setXRange(t_rel - WINDOW_SEC, t_rel, padding=0)
        else:
            self.amp_plot.setXRange(0, WINDOW_SEC, padding=0)
            self.dev_plot.setXRange(0, WINDOW_SEC, padding=0)
            self.aux_plot.setXRange(0, WINDOW_SEC, padding=0)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._plot_timer.stop()
        if self._worker is not None:
            self._worker.stop()
            self._worker.wait(2000)
        event.accept()


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("IR Tracking v1")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
