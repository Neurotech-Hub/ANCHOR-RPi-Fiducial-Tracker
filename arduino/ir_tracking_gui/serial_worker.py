"""Background serial reader for the IR detector CSV stream."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

import serial
import serial.tools.list_ports
from PySide6.QtCore import QMutex, QThread, Signal


BAUD = 115200

# millis,A1,A2,A3,A4,F1,F2,F3,F4,N1,N2,N3,N4,X,Y,total,minADC,maxADC,meanADC,p2pADC
NUM_FIELDS = 20
CSV_HEADER_PREFIX = "millis,A1,A2,A3,A4"

EMITTER_NAMES = ("E1 1kHz", "E2 1.5kHz", "E3 2.25kHz", "E4 3.25kHz")


@dataclass(frozen=True)
class Sample:
    """One processed detector block; ``t_mono`` is host monotonic seconds."""

    t_mono: float
    device_ms: int
    raw: Tuple[float, float, float, float]
    filtered: Tuple[float, float, float, float]
    normalized: Tuple[float, float, float, float]
    x: float
    y: float
    total: float
    min_adc: float
    max_adc: float
    mean_adc: float
    p2p_adc: float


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
    if line.startswith(CSV_HEADER_PREFIX):
        return None
    parts = line.split(",")
    if len(parts) != NUM_FIELDS:
        return None
    try:
        vals = [float(p.strip()) for p in parts]
    except ValueError:
        return None
    return Sample(
        t_mono=t_mono,
        device_ms=int(vals[0]),
        raw=(vals[1], vals[2], vals[3], vals[4]),
        filtered=(vals[5], vals[6], vals[7], vals[8]),
        normalized=(vals[9], vals[10], vals[11], vals[12]),
        x=vals[13],
        y=vals[14],
        total=vals[15],
        min_adc=vals[16],
        max_adc=vals[17],
        mean_adc=vals[18],
        p2p_adc=vals[19],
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
                timeout=0.2,
            )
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
            try:
                raw = self._ser.readline()
            except serial.SerialException as exc:
                self.error.emit(f"Device disconnected: {exc}")
                return
            if not raw:
                continue
            try:
                line = raw.decode("utf-8", errors="replace")
            except Exception:
                continue
            sample = parse_sample_line(line, time.monotonic())
            if sample is not None:
                self.sample.emit(sample)

    def _close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None
