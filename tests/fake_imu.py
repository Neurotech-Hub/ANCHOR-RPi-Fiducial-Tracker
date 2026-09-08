"""Fake Movesense BLE client for IMU engine tests (no bluetooth)."""

from __future__ import annotations

import queue
import time

import numpy as np

from headtrack.imu.ble import IMUBatch

GRAVITY = 9.80665


def make_batch(
    n: int = 4,
    acc: tuple[float, float, float] = (0.0, GRAVITY, 0.0),
    gyro: tuple[float, float, float] = (0.0, 0.0, 0.0),
    sensor_ts_ms: int = 0,
) -> IMUBatch:
    return IMUBatch(
        received_monotonic_s=time.monotonic(),
        sensor_timestamp_ms=sensor_ts_ms,
        acc=np.tile(np.asarray(acc, dtype=np.float64), (n, 1)),
        gyro=np.tile(np.asarray(gyro, dtype=np.float64), (n, 1)),
    )


class FakeIMUClient:
    """Same facade as MovesenseClient; batches are pushed by the test."""

    def __init__(self):
        self._queue: queue.Queue[IMUBatch] = queue.Queue()
        self.started = False
        self.connected = False
        self.rate_hz = 52
        self.scan_results: list[dict] = []
        self.connect_calls: list[tuple[str, str | None]] = []

    # lifecycle
    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.started = False
        self.connected = False

    # facade
    def scan(self, timeout_s: float | None = None) -> list[dict]:
        return self.scan_results

    def connect(self, address: str, name: str | None = None) -> None:
        self.connect_calls.append((address, name))
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def set_sample_rate(self, rate_hz: int) -> None:
        self.rate_hz = int(rate_hz)

    def get_batch(self, timeout_s: float = 0.05) -> IMUBatch | None:
        try:
            return self._queue.get(timeout=timeout_s)
        except queue.Empty:
            return None

    def status(self) -> dict:
        return {
            "connected": self.connected,
            "connecting": False,
            "subscribed": self.connected,
            "device_name": "Movesense 123456789" if self.connected else None,
            "device_address": "AA:BB:CC:DD:EE:FF" if self.connected else None,
            "rate_hz": self.rate_hz,
            "last_sample_age_ms": None,
            "packets": 0,
            "dropped_batches": 0,
            "reconnects": 0,
            "serial": None,
            "firmware": None,
            "error": None,
        }

    # test helper
    def push(self, batch: IMUBatch) -> None:
        self._queue.put(batch)
