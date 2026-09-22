"""Main window: serial toolbar, X/Y readout, amplitude + spatial plots."""

from __future__ import annotations

import sys
import time
from collections import deque
from typing import Deque, List, Optional

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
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

from ir_tracking_gui.serial_worker import (
    EMITTER_NAMES,
    Sample,
    SerialWorker,
    list_serial_ports,
)


WINDOW_SEC = 30.0

# Cool → warm per emitter index (matches ring: top / right / bottom / left).
EMITTER_COLORS = (
    QColor(80, 180, 255),   # E1 top
    QColor(80, 220, 120),   # E2 right
    QColor(240, 180, 60),   # E3 bottom
    QColor(220, 90, 90),    # E4 left
)
XY_COLOR = QColor(240, 240, 250)
TOTAL_COLOR = QColor(180, 180, 200)
P2P_COLOR = QColor(160, 140, 200)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("IR Tracking")
        self.resize(1100, 860)

        self._worker: Optional[SerialWorker] = None
        self._t0: Optional[float] = None
        self._last_hz_time = time.monotonic()
        self._hz_count = 0
        self._rate_hz = 0.0

        self._t: Deque[float] = deque()
        self._filtered: List[Deque[float]] = [deque() for _ in range(4)]
        self._normalized: List[Deque[float]] = [deque() for _ in range(4)]
        self._x: Deque[float] = deque()
        self._y: Deque[float] = deque()
        self._total: Deque[float] = deque()
        self._p2p: Deque[float] = deque()

        self._build_ui()
        self._scan_ports()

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

        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet("color: #666; font-size: 16px;")
        bar.addWidget(self.status_dot)

        self.status_label = QLabel("Disconnected")
        bar.addWidget(self.status_label)
        layout.addLayout(bar)

        readout = QHBoxLayout()
        readout.setAlignment(Qt.AlignCenter)

        self.x_block = self._readout_column("X", "—")
        self.y_block = self._readout_column("Y", "—")
        self.total_block = self._readout_column("TOTAL", "—")
        readout.addLayout(self.x_block[0])
        readout.addSpacing(40)
        readout.addLayout(self.y_block[0])
        readout.addSpacing(40)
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

        mid = QHBoxLayout()

        self.norm_plot = pg.PlotWidget()
        self.norm_plot.setLabel("left", "Normalized")
        self.norm_plot.setLabel("bottom", "Time", units="s")
        self.norm_plot.showGrid(x=True, y=True, alpha=0.25)
        self.norm_plot.addLegend(offset=(10, 10))
        self.norm_plot.setYRange(0, 1.05, padding=0)
        self.norm_plot.setXRange(0, WINDOW_SEC)
        self.norm_curves = []
        for i, name in enumerate(("N1", "N2", "N3", "N4")):
            curve = self.norm_plot.plot(
                pen=pg.mkPen(EMITTER_COLORS[i], width=1.8),
                name=name,
            )
            self.norm_curves.append(curve)
        mid.addWidget(self.norm_plot, stretch=2)

        self.xy_plot = pg.PlotWidget()
        self.xy_plot.setLabel("left", "Y (N1−N3)")
        self.xy_plot.setLabel("bottom", "X (N2−N4)")
        self.xy_plot.showGrid(x=True, y=True, alpha=0.25)
        self.xy_plot.setXRange(-1.05, 1.05, padding=0)
        self.xy_plot.setYRange(-1.05, 1.05, padding=0)
        self.xy_plot.setAspectLocked(True)
        self.xy_curve = self.xy_plot.plot(
            pen=None,
            symbol="o",
            symbolSize=6,
            symbolBrush=XY_COLOR,
            symbolPen=None,
        )
        self.xy_latest = self.xy_plot.plot(
            pen=None,
            symbol="o",
            symbolSize=14,
            symbolBrush=QColor(255, 255, 255),
            symbolPen=pg.mkPen("#888", width=1),
        )
        mid.addWidget(self.xy_plot, stretch=1)
        layout.addLayout(mid, stretch=2)

        self.aux_plot = pg.PlotWidget()
        self.aux_plot.setLabel("left", "Intensity / ADC")
        self.aux_plot.setLabel("bottom", "Time", units="s")
        self.aux_plot.showGrid(x=True, y=True, alpha=0.25)
        self.aux_plot.addLegend(offset=(10, 10))
        self.aux_plot.enableAutoRange(axis="y", enable=True)
        self.aux_plot.setXRange(0, WINDOW_SEC)
        self.total_curve = self.aux_plot.plot(
            pen=pg.mkPen(TOTAL_COLOR, width=2),
            name="total",
        )
        self.p2p_curve = self.aux_plot.plot(
            pen=pg.mkPen(P2P_COLOR, width=1.5),
            name="p2p ADC",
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
        self.x_block[1].setText("—")
        self.y_block[1].setText("—")
        self.total_block[1].setText("—")
        self._worker = SerialWorker(device)
        self._worker.sample.connect(self._on_sample)
        self._worker.status.connect(self._on_status)
        self._worker.error.connect(self._on_error)
        self._worker.finished_clean.connect(self._on_worker_finished)
        self._worker.start()

        self.connect_btn.setText("Disconnect")
        self.scan_btn.setEnabled(False)
        self.port_combo.setEnabled(False)
        self._set_dot("#3c9")

    def _disconnect(self) -> None:
        if self._worker is None:
            return
        self._worker.stop()
        self.connect_btn.setEnabled(False)
        self.status_label.setText("Disconnecting…")

    def _on_worker_finished(self) -> None:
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

    def _clear_buffers(self) -> None:
        self._t0 = None
        self._t.clear()
        for d in self._filtered:
            d.clear()
        for d in self._normalized:
            d.clear()
        self._x.clear()
        self._y.clear()
        self._total.clear()
        self._p2p.clear()
        self._hz_count = 0
        self._rate_hz = 0.0
        self._last_hz_time = time.monotonic()
        for curve in self.amp_curves:
            curve.setData([], [])
        for curve in self.norm_curves:
            curve.setData([], [])
        self.xy_curve.setData([], [])
        self.xy_latest.setData([], [])
        self.total_curve.setData([], [])
        self.p2p_curve.setData([], [])
        self.amp_plot.setXRange(0, WINDOW_SEC, padding=0)
        self.norm_plot.setXRange(0, WINDOW_SEC, padding=0)
        self.aux_plot.setXRange(0, WINDOW_SEC, padding=0)

    def _on_sample(self, sample: Sample) -> None:
        if self._t0 is None:
            self._t0 = sample.t_mono
        t_rel = sample.t_mono - self._t0

        self._t.append(t_rel)
        for i in range(4):
            self._filtered[i].append(sample.filtered[i])
            self._normalized[i].append(sample.normalized[i])
        self._x.append(sample.x)
        self._y.append(sample.y)
        self._total.append(sample.total)
        self._p2p.append(sample.p2p_adc)

        self.x_block[1].setText(f"{sample.x:+.3f}")
        self.y_block[1].setText(f"{sample.y:+.3f}")
        self.total_block[1].setText(f"{sample.total:.1f}")

        while self._t and (t_rel - self._t[0]) > WINDOW_SEC:
            self._t.popleft()
            for d in self._filtered:
                d.popleft()
            for d in self._normalized:
                d.popleft()
            self._x.popleft()
            self._y.popleft()
            self._total.popleft()
            self._p2p.popleft()

        t = np.fromiter(self._t, dtype=np.float64)
        for i, curve in enumerate(self.amp_curves):
            curve.setData(t, np.fromiter(self._filtered[i], dtype=np.float64))
        for i, curve in enumerate(self.norm_curves):
            curve.setData(t, np.fromiter(self._normalized[i], dtype=np.float64))

        xs = np.fromiter(self._x, dtype=np.float64)
        ys = np.fromiter(self._y, dtype=np.float64)
        self.xy_curve.setData(xs, ys)
        if len(xs):
            self.xy_latest.setData([xs[-1]], [ys[-1]])

        self.total_curve.setData(t, np.fromiter(self._total, dtype=np.float64))
        self.p2p_curve.setData(t, np.fromiter(self._p2p, dtype=np.float64))

        if t_rel > WINDOW_SEC:
            self.amp_plot.setXRange(t_rel - WINDOW_SEC, t_rel, padding=0)
            self.norm_plot.setXRange(t_rel - WINDOW_SEC, t_rel, padding=0)
            self.aux_plot.setXRange(t_rel - WINDOW_SEC, t_rel, padding=0)
        else:
            self.amp_plot.setXRange(0, WINDOW_SEC, padding=0)
            self.norm_plot.setXRange(0, WINDOW_SEC, padding=0)
            self.aux_plot.setXRange(0, WINDOW_SEC, padding=0)

        self._hz_count += 1
        now = time.monotonic()
        dt = now - self._last_hz_time
        if dt >= 1.0:
            self._rate_hz = self._hz_count / dt
            self._hz_count = 0
            self._last_hz_time = now
            self.status_label.setText(f"Connected  ·  {self._rate_hz:.0f} Hz")

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker is not None:
            self._worker.stop()
            self._worker.wait(2000)
        event.accept()


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("IR Tracking")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
