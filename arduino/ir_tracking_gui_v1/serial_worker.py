"""Background serial reader for the IR detector CSV stream."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

import serial
import serial.tools.list_ports
from PySide6.QtCore import QMutex, QThread, Signal


BAUD = 115200

# millis,F1,F2,F3,F4,F5,F6  (filtered Goertzel amplitudes)
NUM_CHANNELS = 6
NUM_FIELDS = 1 + NUM_CHANNELS
CSV_HEADER_PREFIX = "millis,F1"

# Matches IR_Emitter_v1 emitters[] / IR_Detector_v1 TARGET_FREQUENCIES order.
EMITTER_NAMES = (
    "E1 1kHz",
    "E2 1.875kHz",
    "E3 2.5kHz",
    "E4 3.625kHz",
    "E5 4.125kHz",
    "E6 4.875kHz",
)


@dataclass(frozen=True)
class Sample:
    """One detector block; ``t_mono`` is host monotonic seconds."""

    t_mono: float
    device_ms: int
    filtered: Tuple[float, ...]
    total: float


def list_serial_ports() -> List[Tuple[str, str]]:
    """Return (device, description) pairs for available serial ports."""
    ports = []
    for info in serial.tools.list_ports.comports():
        desc = info.description or "Serial"
        ports.append((info.device, f"{info.device} — {desc}"))
    return ports


def parse_sample_line(line: str, t_mono: float) -> Optional[Sample]:
    """Parse one CSV data row; skip header / #diag / other chatter."""
    line = line.strip()
    if not line or line.startswith("#") or line.startswith("millis"):
        return None
    parts = line.split(",")
    if len(parts) != NUM_FIELDS:
        return None
    try:
        vals = [float(p.strip()) for p in parts]
    except ValueError:
        return None

    filtered = tuple(vals[1 : 1 + NUM_CHANNELS])
    return Sample(
        t_mono=t_mono,
        device_ms=int(vals[0]),
        filtered=filtered,
        total=float(sum(filtered)),
    )


class SerialWorker(QThread):
    """Read detector CSV samples off the UI thread."""

    sample = Signal(object)  # Sample
    status = Signal(str)
    error = Signal(str)
    finished_clean = Signal()

    def __init__(self, port: str, baud: int = BAUD, parent=None) -> None:
        super().__init__(parent)
        self._port_name = port
        self._baud = baud
        self._stop = False
        self._mutex = QMutex()
        self._ser: Optional[serial.Serial] = None

    def stop(self) -> None:
        self._mutex.lock()
        self._stop = True
        self._mutex.unlock()

    def _should_stop(self) -> bool:
        self._mutex.lock()
        flag = self._stop
        self._mutex.unlock()
        return flag

    def run(self) -> None:
        try:
            self._ser = serial.Serial(
                self._port_name,
                self._baud,
                timeout=0.05,
            )
            try:
                self._ser.set_buffer_size(rx_size=65536)
            except Exception:
                pass
            self._ser.reset_input_buffer()
        except serial.SerialException as exc:
            self.error.emit(f"Open failed: {exc}")
            self.finished_clean.emit()
            return

        self.status.emit("Streaming")
        try:
            self._read_loop()
        finally:
            self._close()
            self.finished_clean.emit()

    def _read_loop(self) -> None:
        while not self._should_stop():
            latest: Optional[Sample] = None
            try:
                while True:
                    raw = self._ser.readline()
                    if not raw:
                        break
                    try:
                        line = raw.decode("utf-8", errors="replace")
                    except Exception:
                        continue
                    sample = parse_sample_line(line, time.monotonic())
                    if sample is not None:
                        latest = sample
                    if self._ser.in_waiting == 0:
                        break
            except serial.SerialException as exc:
                self.error.emit(f"Device disconnected: {exc}")
                return
            if latest is not None:
                self.sample.emit(latest)

    def _close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None
