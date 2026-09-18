"""Main window: serial toolbar, AbsDelta readout, channel + motion plots."""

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
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from as7341_gui.imu_worker import (
    STALE_AFTER_S,
    IMUWorker,
    MovesenseClient,
    ScanThread,
)
from as7341_gui.serial_worker import (
    CHANNEL_NAMES,
    NUM_CHANNELS,
    Sample,
    SerialWorker,
    list_serial_ports,
)


WINDOW_SEC = 30.0
MOTION_Y_MIN_MAX = 10.0  # Y-axis never smaller than 0..this; grows with data
# Chromaticity AbsDelta is small; scale for readout/plot (milli-units).
MOTION_DISPLAY_SCALE = 1000.0

# Distinct pens for F1–F8, Clear, NIR (approx spectral → cool→warm, then gray/IR).
CHANNEL_COLORS = (
    QColor(120, 40, 180),   # F1 415 violet
    QColor(60, 60, 220),    # F2 445 blue
    QColor(40, 140, 220),   # F3 480 cyan-blue
    QColor(40, 200, 120),   # F4 515 green
    QColor(140, 220, 60),   # F5 555 yellow-green
    QColor(230, 200, 40),   # F6 590 yellow
    QColor(240, 120, 40),   # F7 630 orange
    QColor(220, 50, 50),    # F8 680 red
    QColor(200, 200, 210),  # Clear
    QColor(160, 100, 100),  # NIR
)
MOTION_COLOR = QColor(240, 240, 250)

# Motion uses R/G/B spectral bands only: F7 (630 nm), F4 (515 nm), F3 (480 nm).
MOTION_CHANNEL_INDICES = (6, 3, 2)  # R, G, B


def rgb_normalized(channels: Tuple[int, ...]) -> Tuple[float, float, float]:
    """Return (R,G,B) / mean(R,G,B) from differential channel counts."""
    r = float(channels[MOTION_CHANNEL_INDICES[0]])
    g = float(channels[MOTION_CHANNEL_INDICES[1]])
    b = float(channels[MOTION_CHANNEL_INDICES[2]])
    mean = (r + g + b) / 3.0
    if abs(mean) < 1e-6:
        return (0.0, 0.0, 0.0)
    return (r / mean, g / mean, b / mean)


def abs_delta_sum_raw(
    channels: Tuple[int, ...], baseline: Tuple[int, ...]
) -> float:
    """Sum |Δ| on raw R/G/B counts vs Zero."""
    return float(
        sum(
            abs(int(channels[i]) - int(baseline[i]))
            for i in MOTION_CHANNEL_INDICES
        )
    )


def abs_delta_sum_norm(
    channels: Tuple[int, ...], baseline_rgb: Tuple[float, float, float]
) -> float:
    """Sum |Δ| on Avg(R,G,B)-normalized RGB (chromaticity vs Zero)."""
    cur = rgb_normalized(channels)
    return sum(abs(c - b) for c, b in zip(cur, baseline_rgb))


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("AS7341 Sensitivity")
        self.resize(1000, 780)

        self._worker: Optional[SerialWorker] = None
        self._t0: Optional[float] = None
        self._last_hz_time = time.monotonic()
        self._hz_count = 0
        self._rate_hz = 0.0
        self._zero_channels: Optional[Tuple[int, ...]] = None
        self._last_channels: Optional[Tuple[int, ...]] = None

        self._t: Deque[float] = deque()
        self._channels: List[Deque[float]] = [
            deque() for _ in range(NUM_CHANNELS)
        ]
        self._motion: Deque[float] = deque()
        self._held_motion: Optional[float] = None
        self._imu_still = True

        self._imu_client = MovesenseClient()
        self._imu_client.start()
        self._imu_worker: Optional[IMUWorker] = None
        self._imu_scan_thread: Optional[ScanThread] = None

        self._build_ui()
        self._scan_ports()
        self._imu_status_timer = QTimer(self)
        self._imu_status_timer.setInterval(250)
        self._imu_status_timer.timeout.connect(self._refresh_imu_status_text)
        self._imu_status_timer.start()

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
        self.zero_btn.clicked.connect(self._zero)
        bar.addWidget(self.zero_btn)

        self.normalize_cb = QCheckBox("Normalize R/G/B")
        self.normalize_cb.setChecked(True)
        self.normalize_cb.setToolTip(
            "On: AbsDelta on (R,G,B)/Avg (×1000). Off: raw |ΔR|+|ΔG|+|ΔB|."
        )
        self.normalize_cb.toggled.connect(self._on_normalize_toggled)
        bar.addWidget(self.normalize_cb)

        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet("color: #666; font-size: 16px;")
        bar.addWidget(self.status_dot)

        self.status_label = QLabel("Disconnected")
        bar.addWidget(self.status_label)
        layout.addLayout(bar)

        imu_bar = QHBoxLayout()
        imu_bar.addWidget(QLabel("IMU:"))
        self.imu_combo = QComboBox()
        self.imu_combo.setMinimumWidth(280)
        self.imu_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.imu_combo.addItem("(scan for Movesense)", None)
        self.imu_combo.currentIndexChanged.connect(self._update_imu_connect_btn)
        imu_bar.addWidget(self.imu_combo, stretch=1)

        self.imu_scan_btn = QPushButton("Scan")
        self.imu_scan_btn.clicked.connect(self._scan_imu)
        imu_bar.addWidget(self.imu_scan_btn)

        self.imu_connect_btn = QPushButton("Connect")
        self.imu_connect_btn.setEnabled(False)
        self.imu_connect_btn.clicked.connect(self._toggle_imu)
        imu_bar.addWidget(self.imu_connect_btn)

        self.fuse_cb = QCheckBox("Fuse IMU")
        self.fuse_cb.setChecked(True)
        self.fuse_cb.setToolTip(
            "When connected and still, hold AbsDelta (ignore optical drift). "
            "When moving, pass through live AS7341 motion."
        )
        self.fuse_cb.toggled.connect(self._on_fuse_toggled)
        imu_bar.addWidget(self.fuse_cb)

        self.imu_dot = QLabel("●")
        self.imu_dot.setStyleSheet("color: #666; font-size: 16px;")
        imu_bar.addWidget(self.imu_dot)

        self.imu_status = QLabel("Disconnected")
        imu_bar.addWidget(self.imu_status)
        layout.addLayout(imu_bar)

        readout = QVBoxLayout()
        readout.setAlignment(Qt.AlignCenter)

        title = QLabel("ABS DELTA")
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet("color: #aaa; letter-spacing: 2px;")
        readout.addWidget(title)

        self.motion_label = QLabel("—")
        self.motion_label.setAlignment(Qt.AlignCenter)
        font = QFont()
        font.setPointSize(56)
        font.setBold(True)
        self.motion_label.setFont(font)
        self.motion_label.setStyleSheet("color: #ffffff;")
        readout.addWidget(self.motion_label)

        self.unit_label = QLabel()
        self.unit_label.setAlignment(Qt.AlignCenter)
        self.unit_label.setStyleSheet("color: #888; letter-spacing: 1px;")
        self._update_unit_label()
        readout.addWidget(self.unit_label)
        layout.addLayout(readout)

        pg.setConfigOptions(antialias=True, foreground="d", background="#1c1c20")

        self.channel_plot = pg.PlotWidget()
        self.channel_plot.setLabel("left", "Counts")
        self.channel_plot.setLabel("bottom", "Time", units="s")
        self.channel_plot.showGrid(x=True, y=True, alpha=0.25)
        self.channel_plot.addLegend(offset=(10, 10))
        self.channel_plot.enableAutoRange(axis="y", enable=True)
        self.channel_plot.setXRange(0, WINDOW_SEC)

        self.channel_curves = []
        for i, name in enumerate(CHANNEL_NAMES):
            curve = self.channel_plot.plot(
                pen=pg.mkPen(CHANNEL_COLORS[i], width=1.5),
                name=name,
            )
            self.channel_curves.append(curve)
        layout.addWidget(self.channel_plot, stretch=3)

        self.motion_plot = pg.PlotWidget()
        self.motion_plot.setLabel("left", "Motion")
        self.motion_plot.setLabel("bottom", "Time", units="s")
        self.motion_plot.showGrid(x=True, y=True, alpha=0.25)
        self.motion_plot.enableAutoRange(axis="y", enable=False)
        self.motion_plot.setYRange(0, MOTION_Y_MIN_MAX, padding=0)
        self.motion_plot.setXRange(0, WINDOW_SEC)
        self.motion_curve = self.motion_plot.plot(
            pen=pg.mkPen(MOTION_COLOR, width=3),
            name="Motion",
        )
        layout.addWidget(self.motion_plot, stretch=2)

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
            QCheckBox { spacing: 8px; }
            QCheckBox::indicator {
                width: 16px;
                height: 16px;
                border: 1px solid #666;
                border-radius: 3px;
                background: #1c1c20;
            }
            QCheckBox::indicator:checked { background: #3c9; }
            QPushButton:hover { background-color: #35353c; }
            QPushButton:disabled { color: #666; }
            QComboBox::drop-down { border: none; }
            """
        )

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
        self._update_imu_connect_btn()

    def _update_imu_connect_btn(self) -> None:
        if self._imu_worker is not None:
            self.imu_connect_btn.setEnabled(True)
            return
        self.imu_connect_btn.setEnabled(self.imu_combo.currentData() is not None)

    def _scan_imu(self) -> None:
        if self._imu_worker is not None:
            self.imu_status.setText("Disconnect IMU to scan")
            return
        if self._imu_scan_thread is not None and self._imu_scan_thread.isRunning():
            return
        self.imu_scan_btn.setEnabled(False)
        self.imu_status.setText("Scanning…")
        self._set_imu_dot("#cc8")
        self._imu_scan_thread = ScanThread(self._imu_client)
        self._imu_scan_thread.result.connect(self._on_imu_scan_result)
        self._imu_scan_thread.failed.connect(self._on_imu_scan_failed)
        self._imu_scan_thread.finished.connect(self._on_imu_scan_finished)
        self._imu_scan_thread.start()

    def _on_imu_scan_result(self, devices: list) -> None:
        current = self.imu_combo.currentData()
        self.imu_combo.clear()
        if not devices:
            self.imu_combo.addItem("(no Movesense found)", None)
            self.imu_status.setText("No IMU found")
            self._set_imu_dot("#666")
            return
        for dev in devices:
            rssi = dev.get("rssi")
            rssi_s = f"  {rssi} dBm" if rssi is not None else ""
            label = f"{dev['name']} — {dev['address']}{rssi_s}"
            self.imu_combo.addItem(label, (dev["address"], dev["name"]))
        if current:
            idx = self.imu_combo.findData(current)
            if idx >= 0:
                self.imu_combo.setCurrentIndex(idx)
        self.imu_status.setText(f"{len(devices)} found")
        self._set_imu_dot("#666")

    def _on_imu_scan_failed(self, msg: str) -> None:
        self.imu_status.setText(f"Scan failed: {msg}")
        self._set_imu_dot("#c44")

    def _on_imu_scan_finished(self) -> None:
        self.imu_scan_btn.setEnabled(self._imu_worker is None)
        self._update_imu_connect_btn()

    def _toggle_imu(self) -> None:
        if self._imu_worker is not None:
            self._disconnect_imu()
        else:
            self._connect_imu()

    def _connect_imu(self) -> None:
        target = self.imu_combo.currentData()
        if not target:
            self.imu_status.setText("No IMU selected")
            return
        address, name = target
        self._held_motion = None
        self._imu_still = True
        self._imu_worker = IMUWorker(self._imu_client, address, name)
        self._imu_worker.still_changed.connect(self._on_imu_still)
        self._imu_worker.streaming.connect(self._on_imu_streaming)
        self._imu_worker.error.connect(self._on_imu_error)
        self._imu_worker.finished_clean.connect(self._on_imu_finished)
        self._imu_worker.start()
        self.imu_connect_btn.setText("Disconnect")
        self.imu_scan_btn.setEnabled(False)
        self.imu_combo.setEnabled(False)
        self.imu_status.setText("Connecting…")
        self._set_imu_dot("#cc8")

    def _disconnect_imu(self) -> None:
        if self._imu_worker is None:
            return
        self._imu_worker.stop()
        self.imu_connect_btn.setEnabled(False)
        self.imu_status.setText("Disconnecting…")

    def _on_imu_streaming(self) -> None:
        self._set_imu_dot("#3c9")
        self._refresh_imu_status_text()

    def _on_imu_still(self, still: bool) -> None:
        self._imu_still = still
        if still:
            # Capture current optical so further drift is held.
            if self._motion:
                last = self._motion[-1]
                if last == last:  # not NaN
                    self._held_motion = float(last)
        else:
            self._held_motion = None
        self._refresh_imu_status_text()

    def _on_imu_error(self, msg: str) -> None:
        self.imu_status.setText(msg)
        self._set_imu_dot("#c44")

    def _on_imu_finished(self) -> None:
        self._imu_worker = None
        self._held_motion = None
        self.imu_connect_btn.setText("Connect")
        self.imu_connect_btn.setEnabled(True)
        self.imu_scan_btn.setEnabled(True)
        self.imu_combo.setEnabled(True)
        self._update_imu_connect_btn()
        self._set_imu_dot("#666")
        text = self.imu_status.text()
        if text.startswith("Disconnecting") or text.startswith("Streaming") or text.startswith("Still") or text.startswith("Moving"):
            self.imu_status.setText("Disconnected")

    def _on_fuse_toggled(self, _checked: bool = False) -> None:
        self._held_motion = None
        self._refresh_imu_status_text()

    def _fuse_active(self) -> bool:
        if not self.fuse_cb.isChecked() or self._imu_worker is None:
            return False
        st = self._imu_client.status()
        if not st.get("connected") or not st.get("subscribed"):
            return False
        age_ms = st.get("last_sample_age_ms")
        if age_ms is None or age_ms > STALE_AFTER_S * 1000:
            return False
        return True

    def _refresh_imu_status_text(self) -> None:
        if self._imu_worker is None:
            return
        st = self._imu_client.status()
        if st.get("connecting") and not st.get("connected"):
            self.imu_status.setText("Connecting…")
            return
        if not st.get("connected"):
            err = st.get("error")
            self.imu_status.setText(err or "Disconnected")
            return
        motion = "Still" if self._imu_still else "Moving"
        gated = " · gated" if self._fuse_active() and self._imu_still else ""
        self.imu_status.setText(f"{motion}{gated}")

    def _set_imu_dot(self, color: str) -> None:
        self.imu_dot.setStyleSheet(f"color: {color}; font-size: 16px;")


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
        self._zero_channels = None
        self.motion_label.setText("—")
        self._worker = SerialWorker(device)
        self._worker.sample.connect(self._on_sample)
        self._worker.status.connect(self._on_status)
        self._worker.error.connect(self._on_error)
        self._worker.finished_clean.connect(self._on_worker_finished)
        self._worker.start()

        self.connect_btn.setText("Disconnect")
        self.scan_btn.setEnabled(False)
        self.port_combo.setEnabled(False)
        self.zero_btn.setEnabled(True)
        self._set_dot("#3c9")

    def _disconnect(self) -> None:
        if self._worker is None:
            return
        self._worker.stop()
        self.connect_btn.setEnabled(False)
        self.zero_btn.setEnabled(False)
        self.status_label.setText("Disconnecting…")

    def _on_worker_finished(self) -> None:
        self._worker = None
        self.connect_btn.setText("Connect")
        self.connect_btn.setEnabled(True)
        self.scan_btn.setEnabled(True)
        self.port_combo.setEnabled(True)
        self.zero_btn.setEnabled(False)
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
        for d in self._channels:
            d.clear()
        self._motion.clear()
        self._held_motion = None
        self._hz_count = 0
        self._rate_hz = 0.0
        self._last_hz_time = time.monotonic()
        self._last_channels = None
        for curve in self.channel_curves:
            curve.setData([], [])
        self.motion_curve.setData([], [])
        self.channel_plot.setXRange(0, WINDOW_SEC, padding=0)
        self.motion_plot.setXRange(0, WINDOW_SEC, padding=0)
        self.motion_plot.setYRange(0, MOTION_Y_MIN_MAX, padding=0)

    def _update_unit_label(self) -> None:
        if self.normalize_cb.isChecked():
            self.unit_label.setText("motion (RGB/avg, ×1000)")
        else:
            self.unit_label.setText("motion (raw |ΔR|+|ΔG|+|ΔB|)")

    def _on_normalize_toggled(self, _checked: bool = False) -> None:
        self._update_unit_label()
        self._clear_motion_buffer()
        if self._zero_channels is not None:
            self.motion_label.setText("0")
        else:
            self.motion_label.setText("—")

    def _motion_from_channels(self, channels: Tuple[int, ...]) -> float:
        assert self._zero_channels is not None
        if self.normalize_cb.isChecked():
            return (
                abs_delta_sum_norm(channels, rgb_normalized(self._zero_channels))
                * MOTION_DISPLAY_SCALE
            )
        return abs_delta_sum_raw(channels, self._zero_channels)

    def _clear_motion_buffer(self) -> None:
        # Keep channel history length in sync; hide pre-zero motion points.
        self._motion.clear()
        self._motion.extend(float("nan") for _ in range(len(self._t)))
        self._held_motion = None
        self.motion_curve.setData([], [])
        self.motion_plot.setYRange(0, MOTION_Y_MIN_MAX, padding=0)

    def _zero(self) -> None:
        if self._last_channels is None:
            self.status_label.setText("Zero: no sample yet")
            return
        if self._fuse_active() and not self._imu_still:
            self.status_label.setText("Zero: wait until IMU is still")
            return
        self._zero_channels = self._last_channels
        self._held_motion = None
        self._clear_motion_buffer()
        self.motion_label.setText("0")
        rate = f"  ·  {self._rate_hz:.0f} Hz" if self._rate_hz > 0 else ""
        self.status_label.setText(f"Zeroed{rate}")

    def _on_sample(self, sample: Sample) -> None:
        if self._t0 is None:
            self._t0 = sample.t_mono
        t_rel = sample.t_mono - self._t0
        self._last_channels = sample.channels

        self._t.append(t_rel)
        for i, v in enumerate(sample.channels):
            self._channels[i].append(float(v))

        if self._zero_channels is not None:
            optical = self._motion_from_channels(sample.channels)
            if self._fuse_active() and self._imu_still:
                if self._held_motion is None:
                    self._held_motion = optical
                motion = self._held_motion
            else:
                if not self._imu_still:
                    self._held_motion = None
                motion = optical
            self._motion.append(motion)
            self.motion_label.setText(str(int(round(motion))))
        else:
            self._motion.append(float("nan"))
            self.motion_label.setText("—")

        while self._t and (t_rel - self._t[0]) > WINDOW_SEC:
            self._t.popleft()
            for d in self._channels:
                d.popleft()
            self._motion.popleft()

        t = np.fromiter(self._t, dtype=np.float64)
        for i, curve in enumerate(self.channel_curves):
            curve.setData(t, np.fromiter(self._channels[i], dtype=np.float64))

        if self._zero_channels is not None:
            m = np.fromiter(self._motion, dtype=np.float64)
            # Hide pre-zero NaNs from the motion curve.
            valid = np.isfinite(m)
            if np.any(valid):
                self.motion_curve.setData(t[valid], m[valid])
                y_max = max(MOTION_Y_MIN_MAX, float(np.max(m[valid])))
                self.motion_plot.setYRange(0, y_max, padding=0.05)
            else:
                self.motion_curve.setData([], [])
                self.motion_plot.setYRange(0, MOTION_Y_MIN_MAX, padding=0)
        else:
            self.motion_curve.setData([], [])
            self.motion_plot.setYRange(0, MOTION_Y_MIN_MAX, padding=0)

        if t_rel > WINDOW_SEC:
            self.channel_plot.setXRange(t_rel - WINDOW_SEC, t_rel, padding=0)
            self.motion_plot.setXRange(t_rel - WINDOW_SEC, t_rel, padding=0)
        else:
            self.channel_plot.setXRange(0, WINDOW_SEC, padding=0)
            self.motion_plot.setXRange(0, WINDOW_SEC, padding=0)

        self._hz_count += 1
        now = time.monotonic()
        dt = now - self._last_hz_time
        if dt >= 1.0:
            self._rate_hz = self._hz_count / dt
            self._hz_count = 0
            self._last_hz_time = now
            prefix = "Zeroed" if self._zero_channels is not None else "Connected"
            self.status_label.setText(f"{prefix}  ·  {self._rate_hz:.0f} Hz")

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker is not None:
            self._worker.stop()
            self._worker.wait(2000)
        if self._imu_worker is not None:
            self._imu_worker.stop()
            self._imu_worker.wait(2000)
        self._imu_client.stop()
        event.accept()


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("AS7341 Sensitivity")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
