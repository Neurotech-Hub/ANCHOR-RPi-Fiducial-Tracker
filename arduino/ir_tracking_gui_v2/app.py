"""Main window for IR_Detector_v2: Zero baseline, amplitude + deviation plots."""

from __future__ import annotations

import math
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

from ir_tracking_gui_v2.geometry import (
    CLOCKWISE_FROM_NORTH,
    DIODE_REFS,
    RING_RADIUS_MM,
    centroid_from_zero,
    ring_xy_mm,
)
from ir_tracking_gui_v2.serial_worker import (
    EMITTER_NAMES,
    NUM_CHANNELS,
    DiagInfo,
    Sample,
    SerialWorker,
    list_serial_ports,
)


WINDOW_SEC = 30.0
PLOT_REFRESH_MS = 50  # redraw plots at ~20 Hz; samples still append immediately
# Light display polish only — firmware owns the main EMA (~0.25 s).
# At ~24 Hz, 0.35 → τ ≈ 0.1 s (avoids stacked lag from a second heavy EMA).
DISPLAY_EMA_ALPHA = 0.35
# Ignore sub-mm centroid wander from residual noise after Zero.
CENTER_DEADBAND_MM = 0.75
RING_MARKER_BASE = 16.0
RING_MARKER_SPAN = 22.0
CENTER_MARKER_BASE = 22.0
CENTER_SIZE_MIN_SCALE = 0.45
CENTER_SIZE_MAX_SCALE = 2.4
# Intensity ratio (total/zero_total) maps to full red/green by this delta.
CENTER_COLOR_FULL_DELTA = 0.35

EMITTER_COLORS = (
    QColor(80, 180, 255),   # LED1 / D1
    QColor(80, 220, 120),   # LED2 / D8
    QColor(240, 180, 60),   # LED3 / D4
    QColor(220, 90, 90),    # LED4 / D9
    QColor(200, 120, 255),  # LED5 / D7
    QColor(255, 140, 80),   # LED6 / D10
)
SUM_DEV_COLOR = QColor(240, 240, 250)
TOTAL_COLOR = QColor(180, 180, 200)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("IR Tracking v2 (TDMA)")
        self.resize(1400, 900)

        self._worker: Optional[SerialWorker] = None
        self._t0: Optional[float] = None
        self._last_hz_time = time.monotonic()
        self._hz_count = 0
        self._rate_hz = 0.0
        self._latest_filtered: Optional[Tuple[float, ...]] = None
        self._display: Optional[List[float]] = None  # GUI EMA of F1..F6
        self._zero: Optional[Tuple[float, ...]] = None
        self._sync_ok: Optional[bool] = None
        self._sync_amp: Optional[float] = None
        self._floor: Optional[float] = None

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
        self.sync_block = self._readout_column("SYNC", "—")
        readout.addLayout(self.dev_block[0])
        readout.addSpacing(40)
        readout.addLayout(self.total_block[0])
        readout.addSpacing(40)
        readout.addLayout(self.sync_block[0])
        layout.addLayout(readout)

        pg.setConfigOptions(antialias=True, foreground="d", background="#1c1c20")

        plots_row = QHBoxLayout()
        plots_row.setSpacing(10)

        left_plots = QVBoxLayout()
        left_plots.setSpacing(10)

        self.amp_plot = pg.PlotWidget()
        self.amp_plot.setLabel("left", "LED amplitude (floor-subtracted)")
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
        left_plots.addWidget(self.amp_plot, stretch=3)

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
                name=f"Δ{name}",
            )
            self.dev_curves.append(curve)
        self.sum_dev_curve = self.dev_plot.plot(
            pen=pg.mkPen(SUM_DEV_COLOR, width=2.5),
            name="ΣΔ",
        )
        left_plots.addWidget(self.dev_plot, stretch=3)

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
        left_plots.addWidget(self.aux_plot, stretch=2)

        plots_row.addLayout(left_plots, stretch=1)
        plots_row.addWidget(self._build_ring_panel(), stretch=1)
        layout.addLayout(plots_row, stretch=1)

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

    def _build_ring_panel(self) -> QWidget:
        panel = QWidget()
        panel.setMinimumWidth(420)
        panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        col = QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)

        title = QLabel(f"Ring  ·  {RING_RADIUS_MM:.0f} mm  ·  N = D10")
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet("color: #aaa; letter-spacing: 1px;")
        col.addWidget(title)

        self.ring_plot = pg.PlotWidget()
        self.ring_plot.setAspectLocked(True)
        self.ring_plot.hideAxis("bottom")
        self.ring_plot.hideAxis("left")
        self.ring_plot.showGrid(x=False, y=False)
        self.ring_plot.setMenuEnabled(False)
        self.ring_plot.setMouseEnabled(x=False, y=False)
        margin = RING_RADIUS_MM * 1.55
        self.ring_plot.setXRange(-margin, margin, padding=0)
        self.ring_plot.setYRange(-margin, margin, padding=0)

        theta = np.linspace(0.0, 2.0 * np.pi, 181)
        cos_t = np.cos(theta)
        sin_t = np.sin(theta)

        # Inner reference rings (mm) + outer LED ring.
        for r_mm, color, width in (
            (12.5, "#3a3a42", 1.0),
            (25.0, "#45454e", 1.0),
            (37.5, "#505058", 1.0),
            (RING_RADIUS_MM, "#666670", 1.4),
        ):
            self.ring_plot.plot(
                r_mm * cos_t,
                r_mm * sin_t,
                pen=pg.mkPen(color, width=width),
            )

        # Crosshair through origin (E–W / N–S).
        cross_pen = pg.mkPen("#4a4a52", width=1.0)
        self.ring_plot.plot(
            [-RING_RADIUS_MM, RING_RADIUS_MM],
            [0.0, 0.0],
            pen=cross_pen,
        )
        self.ring_plot.plot(
            [0.0, 0.0],
            [-RING_RADIUS_MM, RING_RADIUS_MM],
            pen=cross_pen,
        )

        # North tick
        self.ring_plot.plot(
            [0, 0],
            [RING_RADIUS_MM * 0.88, RING_RADIUS_MM * 1.12],
            pen=pg.mkPen("#888", width=1.5),
        )
        n_label = pg.TextItem("N", anchor=(0.5, 1.0), color="#aaa")
        n_label.setPos(0, RING_RADIUS_MM * 1.18)
        self.ring_plot.addItem(n_label)

        self._ring_xy = ring_xy_mm()
        self._ring_spokes = []
        for i, (x, y) in enumerate(self._ring_xy):
            spoke = self.ring_plot.plot(
                [],
                [],
                pen=pg.mkPen(EMITTER_COLORS[i], width=1.6),
            )
            spoke.setVisible(False)
            self._ring_spokes.append(spoke)

        self._ring_spots = []
        self._ring_labels = []
        for i, (x, y) in enumerate(self._ring_xy):
            spot = pg.ScatterPlotItem(
                [x],
                [y],
                size=RING_MARKER_BASE,
                brush=pg.mkBrush(EMITTER_COLORS[i]),
                pen=pg.mkPen("#111", width=1),
            )
            self.ring_plot.addItem(spot)
            self._ring_spots.append(spot)

            scale = 1.32
            text = pg.TextItem(
                f"{DIODE_REFS[i]}\n{EMITTER_NAMES[i].split('/')[0]}",
                anchor=(0.5, 0.5),
                color=EMITTER_COLORS[i],
            )
            text.setPos(x * scale, y * scale)
            self.ring_plot.addItem(text)
            self._ring_labels.append(text)

        self._center_spot = pg.ScatterPlotItem(
            [0.0],
            [0.0],
            size=CENTER_MARKER_BASE,
            brush=pg.mkBrush(QColor(160, 160, 168)),
            pen=pg.mkPen("#111", width=1.5),
        )
        self._center_spot.setVisible(False)
        self.ring_plot.addItem(self._center_spot)

        order = " → ".join(ref for ref, _idx, _ang in CLOCKWISE_FROM_NORTH)
        footer = QLabel(
            f"CW from N: {order}\n"
            "Zero → spokes + center; gray/red/green = intensity vs Zero"
        )
        footer.setAlignment(Qt.AlignCenter)
        footer.setWordWrap(True)
        footer.setStyleSheet("color: #777; font-size: 11px;")
        col.addWidget(self.ring_plot, stretch=1)
        col.addWidget(footer)
        return panel

    @staticmethod
    def _intensity_center_style(ratio: float) -> Tuple[QColor, float]:
        """Map total/zero_total → (color, marker size). Gray at 1, green up, red down."""
        delta = ratio - 1.0
        span = max(CENTER_COLOR_FULL_DELTA, 1e-6)
        t = max(-1.0, min(1.0, delta / span))
        gray = (160, 160, 168)
        if t >= 0.0:
            target = (70, 210, 110)
            u = t
        else:
            target = (220, 75, 75)
            u = -t
        color = QColor(
            int(gray[0] + (target[0] - gray[0]) * u),
            int(gray[1] + (target[1] - gray[1]) * u),
            int(gray[2] + (target[2] - gray[2]) * u),
        )
        size_scale = max(
            CENTER_SIZE_MIN_SCALE,
            min(CENTER_SIZE_MAX_SCALE, ratio),
        )
        return color, CENTER_MARKER_BASE * size_scale

    def _refresh_ring(self) -> None:
        if self._latest_filtered is None:
            sizes = [RING_MARKER_BASE] * NUM_CHANNELS
        else:
            amps = self._latest_filtered
            peak = max(max(amps), 1e-6)
            sizes = [
                RING_MARKER_BASE + RING_MARKER_SPAN * (a / peak)
                for a in amps
            ]
        for i, spot in enumerate(self._ring_spots):
            x, y = self._ring_xy[i]
            spot.setData(
                [x],
                [y],
                size=sizes[i],
                brush=pg.mkBrush(EMITTER_COLORS[i]),
                pen=pg.mkPen("#111", width=1),
            )

        zeroed = self._zero is not None and self._latest_filtered is not None
        if not zeroed:
            self._center_spot.setVisible(False)
            for spoke in self._ring_spokes:
                spoke.setVisible(False)
            return

        amps = self._latest_filtered
        zero = self._zero
        assert amps is not None and zero is not None
        cx, cy = centroid_from_zero(amps, zero, self._ring_xy)
        r = math.hypot(cx, cy)
        if r < CENTER_DEADBAND_MM:
            cx, cy = 0.0, 0.0
        total = float(sum(amps))
        zero_total = float(sum(zero))
        ratio = total / max(zero_total, 1e-9)
        color, csize = self._intensity_center_style(ratio)

        self._center_spot.setVisible(True)
        self._center_spot.setData(
            [cx],
            [cy],
            size=csize,
            brush=pg.mkBrush(color),
            pen=pg.mkPen("#111", width=1.5),
        )
        for i, spoke in enumerate(self._ring_spokes):
            x, y = self._ring_xy[i]
            spoke.setVisible(True)
            spoke.setData([cx, x], [cy, y])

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
        self._display = None
        self._sync_ok = None
        self._sync_amp = None
        self._floor = None
        self.dev_block[1].setText("—")
        self.total_block[1].setText("—")
        self.sync_block[1].setText("—")
        self._worker = SerialWorker(device)
        self._worker.sample.connect(self._on_sample)
        self._worker.diag.connect(self._on_diag)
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

    def _status_suffix(self) -> str:
        parts = []
        if self._rate_hz > 0:
            parts.append(f"{self._rate_hz:.0f} Hz")
        if self._sync_ok is True:
            parts.append("sync ok")
        elif self._sync_ok is False:
            parts.append("sync LOST")
        if self._zero is not None:
            parts.append("zeroed")
        if not parts:
            return ""
        return "  ·  " + "  ·  ".join(parts)

    def _refresh_status(self, prefix: str = "Connected") -> None:
        self.status_label.setText(f"{prefix}{self._status_suffix()}")

    def _on_status(self, msg: str) -> None:
        if msg == "Streaming":
            self._refresh_status("Connected")
        else:
            self.status_label.setText(msg)

    def _on_diag(self, info: DiagInfo) -> None:
        self._sync_ok = info.sync_ok
        self._sync_amp = info.sync_amp
        self._floor = info.floor
        if info.sync_ok:
            amp = f"{info.sync_amp:.0f}" if info.sync_amp is not None else "ok"
            self.sync_block[1].setText(amp)
            self.sync_block[1].setStyleSheet("color: #7ddea0;")
            if self._worker is not None:
                self._set_dot("#3c9")
        else:
            self.sync_block[1].setText("LOST")
            self.sync_block[1].setStyleSheet("color: #e88;")
            if self._worker is not None:
                self._set_dot("#c94")
        if self._worker is not None:
            self._refresh_status("Connected")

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
        self._refresh_ring()
        self._refresh_status("Zeroed")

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
            self._display = None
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
        # GUI display EMA (firmware already applies FILTER_ALPHA).
        if self._display is None:
            self._display = list(sample.filtered)
        else:
            a = DISPLAY_EMA_ALPHA
            for i in range(NUM_CHANNELS):
                self._display[i] += a * (sample.filtered[i] - self._display[i])
        display = tuple(self._display)
        self._latest_filtered = display
        total = float(sum(display))

        if self._t0 is None:
            self._t0 = sample.t_mono
        t_rel = sample.t_mono - self._t0

        self._t.append(t_rel)
        for i in range(NUM_CHANNELS):
            self._filtered[i].append(display[i])
        self._total.append(total)

        if self._zero is not None:
            deltas = tuple(
                display[i] - self._zero[i] for i in range(NUM_CHANNELS)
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

        self.total_block[1].setText(f"{total:.1f}")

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
            self._refresh_status("Connected")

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
        self._refresh_ring()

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
    app.setApplicationName("IR Tracking v2")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
