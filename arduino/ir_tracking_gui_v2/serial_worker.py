"""Background serial reader for IR_Detector_v2 CSV (+ #diag sync status)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

import serial
import serial.tools.list_ports
from PySide6.QtCore import QMutex, QThread, Signal


BAUD = 115200

# millis,F1,F2,F3,F4,F5,F6  (per-LED TDMA amplitudes after dark-floor subtract)
NUM_CHANNELS = 6
NUM_FIELDS = 1 + NUM_CHANNELS
CSV_HEADER_PREFIX = "millis,F1"

# Slot order matches IR_Emitter_v2 / IR_Detector_v2 LED1..LED6
# (ANCHOR_IR-ring_v1-0: D1, D8, D4, D9, D7, D10).
EMITTER_NAMES = (
    "LED1/D1",
    "LED2/D8",
    "LED3/D4",
    "LED4/D9",
    "LED5/D7",
    "LED6/D10",
)

_DIAG_RE = re.compile(
    r"#diag\b.*?\bsync=(?P<sync>\w+)"
    r"(?:\s+syncAmp=(?P<sync_amp>[-+eE0-9.]+))?"
    r"(?:\s+floor=(?P<floor>[-+eE0-9.]+))?"
)


@dataclass(frozen=True)
class Sample:
    """One detector frame; ``t_mono`` is host monotonic seconds."""

    t_mono: float
    device_ms: int
    filtered: Tuple[float, ...]
    total: float


@dataclass(frozen=True)
class DiagInfo:
    """Parsed ``#diag`` line from IR_Detector_v2."""

    sync_ok: bool
    sync_amp: Optional[float]
    floor: Optional[float]
    raw: str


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


def parse_diag_line(line: str) -> Optional[DiagInfo]:
    """Parse a detector ``#diag ... sync=ok|LOST ...`` line."""
    line = line.strip()
    if not line.startswith("#diag"):
        return None
    m = _DIAG_RE.search(line)
    if not m:
        return None
    sync_tok = m.group("sync")
    sync_ok = sync_tok.lower() == "ok"
    sync_amp = None
    floor = None
    if m.group("sync_amp") is not None:
        try:
            sync_amp = float(m.group("sync_amp"))
        except ValueError:
            pass
    if m.group("floor") is not None:
        try:
            floor = float(m.group("floor"))
        except ValueError:
            pass
    return DiagInfo(sync_ok=sync_ok, sync_amp=sync_amp, floor=floor, raw=line)


class SerialWorker(QThread):
    """Read detector CSV samples and #diag off the UI thread."""

    sample = Signal(object)  # Sample
    diag = Signal(object)  # DiagInfo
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
            latest_diag: Optional[DiagInfo] = None
            try:
                while True:
                    raw = self._ser.readline()
                    if not raw:
                        break
                    try:
                        line = raw.decode("utf-8", errors="replace")
                    except Exception:
                        continue
                    diag = parse_diag_line(line)
                    if diag is not None:
                        latest_diag = diag
                        continue
                    sample = parse_sample_line(line, time.monotonic())
                    if sample is not None:
                        latest = sample
                    if self._ser.in_waiting == 0:
                        break
            except serial.SerialException as exc:
                self.error.emit(f"Device disconnected: {exc}")
                return
            if latest_diag is not None:
                self.diag.emit(latest_diag)
            if latest is not None:
                self.sample.emit(latest)

    def _close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None
