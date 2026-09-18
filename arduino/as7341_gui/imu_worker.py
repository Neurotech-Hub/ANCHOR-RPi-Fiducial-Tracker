"""Movesense BLE IMU client + stillness gate for AS7341 fusion."""

from __future__ import annotations

import asyncio
import contextlib
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np
from PySide6.QtCore import QMutex, QThread, Signal


GRAVITY_MS2 = 9.80665
IMU_RATE_HZ = 52
SCAN_TIMEOUT_S = 5.0
STALE_AFTER_S = 0.5

# Stillness: gyro std (bias-robust) + accel near 1 g, with hysteresis.
GYRO_STILL_DPS = 1.5
GYRO_MOVE_DPS = 3.0
ACC_STILL_G = 0.15
ACC_MOVE_G = 0.25
STILL_HOLD_S = 0.4
MOVE_HOLD_S = 0.2
WINDOW_S = 0.5

GSP_WRITE_UUID = "34800001-7185-4d5d-b431-630e7050e8f0"
GSP_NOTIFY_UUID = "34800002-7185-4d5d-b431-630e7050e8f0"
CMD_HELLO = 0
CMD_SUBSCRIBE = 1
CMD_UNSUBSCRIBE = 2
RESP_COMMAND = 1
RESP_DATA = 2
RESP_DATA_PART2 = 3
REF_IMU_SUB = 99
REF_HELLO = 1
FLOAT_SIZE = 4
IMU6_FLOATS_PER_SAMPLE = 6


@dataclass
class IMUBatch:
    received_monotonic_s: float
    acc: np.ndarray  # (n, 3) m/s^2
    gyro: np.ndarray  # (n, 3) deg/s


def parse_imu6_payload(payload: bytes, received_monotonic_s: float) -> Optional[IMUBatch]:
    if len(payload) < 4 + FLOAT_SIZE * IMU6_FLOATS_PER_SAMPLE:
        return None
    body = len(payload) - 4
    if body % (FLOAT_SIZE * IMU6_FLOATS_PER_SAMPLE) != 0:
        return None
    n = body // (FLOAT_SIZE * IMU6_FLOATS_PER_SAMPLE)
    floats = np.frombuffer(payload, dtype="<f4", offset=4, count=n * IMU6_FLOATS_PER_SAMPLE)
    acc = floats[: n * 3].reshape(n, 3).astype(np.float64)
    gyro = floats[n * 3 :].reshape(n, 3).astype(np.float64)
    return IMUBatch(received_monotonic_s, acc, gyro)


class StillnessDetector:
    """Quiet vs moving from gyro std + accel magnitude (no axis registration)."""

    def __init__(self) -> None:
        self.still = True
        self._samples: deque[Tuple[float, np.ndarray, np.ndarray]] = deque()
        self._quiet_s = 0.0
        self._active_s = 0.0
        self._last_t: Optional[float] = None

    def reset(self) -> None:
        self.still = True
        self._samples.clear()
        self._quiet_s = 0.0
        self._active_s = 0.0
        self._last_t = None

    def update(self, batch: IMUBatch) -> bool:
        t = batch.received_monotonic_s
        for i in range(len(batch.gyro)):
            self._samples.append((t, batch.gyro[i], batch.acc[i]))
        cutoff = t - WINDOW_S
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()
        if len(self._samples) < 4:
            return self.still

        gyros = np.stack([g for _, g, _ in self._samples])
        accs = np.stack([a for _, _, a in self._samples])
        gyro_std = float(np.max(np.std(gyros, axis=0)))
        acc_norm = np.linalg.norm(accs, axis=1) / GRAVITY_MS2
        acc_dev = float(np.abs(np.mean(acc_norm) - 1.0))

        quiet = gyro_std <= GYRO_STILL_DPS and acc_dev <= ACC_STILL_G
        active = gyro_std >= GYRO_MOVE_DPS or acc_dev >= ACC_MOVE_G

        dt = 0.0 if self._last_t is None else max(0.0, t - self._last_t)
        self._last_t = t
        if quiet:
            self._quiet_s += dt
            self._active_s = 0.0
        elif active:
            self._active_s += dt
            self._quiet_s = 0.0

        if self.still and self._active_s >= MOVE_HOLD_S:
            self.still = False
        elif not self.still and self._quiet_s >= STILL_HOLD_S:
            self.still = True
        return self.still


@dataclass
class _ClientState:
    connected: bool = False
    connecting: bool = False
    subscribed: bool = False
    device_name: Optional[str] = None
    device_address: Optional[str] = None
    last_data_monotonic_s: Optional[float] = None
    error: Optional[str] = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class MovesenseClient:
    """Threaded BLE client streaming /Meas/IMU6 from one Movesense sensor."""

    def __init__(self) -> None:
        self._queue: queue.Queue[IMUBatch] = queue.Queue(maxsize=256)
        self._state = _ClientState()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._target_address: Optional[str] = None
        self._connect_generation = 0
        self._partial: Optional[bytes] = None
        self._bleak_client = None

    def start(self) -> None:
        if self._thread is not None:
            return
        ready = threading.Event()

        def run() -> None:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            ready.set()
            self._loop.run_forever()
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            with contextlib.suppress(Exception):
                self._loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            self._loop.close()

        self._thread = threading.Thread(target=run, name="as7341-movesense", daemon=True)
        self._thread.start()
        ready.wait(timeout=5)

    def stop(self) -> None:
        if self._loop is None:
            return
        self.disconnect()
        loop = self._loop
        self._loop = None
        loop.call_soon_threadsafe(loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def scan(self, timeout_s: float = SCAN_TIMEOUT_S) -> List[dict]:
        if self._loop is None:
            raise RuntimeError("BLE client not started")
        future = asyncio.run_coroutine_threadsafe(self._scan(timeout_s), self._loop)
        return future.result(timeout=timeout_s + 10)

    def connect(self, address: str, name: Optional[str] = None) -> None:
        if self._loop is None:
            raise RuntimeError("BLE client not started")
        self._target_address = address
        self._connect_generation += 1
        generation = self._connect_generation
        with self._state.lock:
            self._state.error = None
            self._state.device_address = address
            if name:
                self._state.device_name = name
        asyncio.run_coroutine_threadsafe(
            self._connection_loop(address, generation), self._loop
        )

    def disconnect(self) -> None:
        self._target_address = None
        self._connect_generation += 1
        if self._loop is not None:
            asyncio.run_coroutine_threadsafe(self._disconnect_current(), self._loop)

    def get_batch(self, timeout_s: float = 0.05) -> Optional[IMUBatch]:
        try:
            return self._queue.get(timeout=timeout_s)
        except queue.Empty:
            return None

    def status(self) -> dict:
        s = self._state
        with s.lock:
            age_ms = None
            if s.last_data_monotonic_s is not None:
                age_ms = int((time.monotonic() - s.last_data_monotonic_s) * 1000)
            return {
                "connected": s.connected,
                "connecting": s.connecting,
                "subscribed": s.subscribed,
                "device_name": s.device_name,
                "device_address": s.device_address,
                "last_sample_age_ms": age_ms,
                "error": s.error,
            }

    async def _scan(self, timeout_s: float) -> List[dict]:
        from bleak import BleakScanner

        found: dict[str, dict] = {}
        devices = await BleakScanner.discover(timeout=timeout_s, return_adv=True)
        for device, adv in devices.values():
            name = device.name or adv.local_name or ""
            if "movesense" not in name.lower():
                continue
            found[device.address] = {
                "name": name,
                "address": device.address,
                "rssi": adv.rssi,
            }
        return sorted(found.values(), key=lambda d: -(d["rssi"] or -999))

    async def _disconnect_current(self) -> None:
        client = self._bleak_client
        self._bleak_client = None
        with self._state.lock:
            self._state.connected = False
            self._state.connecting = False
            self._state.subscribed = False
        if client is not None:
            with contextlib.suppress(Exception):
                await client.disconnect()

    async def _connection_loop(self, address: str, generation: int) -> None:
        from bleak import BleakClient

        backoff = 1.0
        while generation == self._connect_generation and self._loop is not None:
            disconnected = asyncio.Event()

            def on_disconnect(_client) -> None:
                disconnected.set()

            with self._state.lock:
                self._state.connecting = True
                self._state.error = None
            client = BleakClient(address, disconnected_callback=on_disconnect)
            try:
                await client.connect()
                self._bleak_client = client
                self._partial = None
                await client.start_notify(GSP_NOTIFY_UUID, self._on_notify)
                with contextlib.suppress(Exception):
                    await client.write_gatt_char(
                        GSP_WRITE_UUID, bytes([CMD_HELLO, REF_HELLO]), response=True
                    )
                await client.write_gatt_char(
                    GSP_WRITE_UUID,
                    bytes([CMD_SUBSCRIBE, REF_IMU_SUB])
                    + f"/Meas/IMU6/{IMU_RATE_HZ}".encode("utf-8"),
                    response=True,
                )
                with self._state.lock:
                    self._state.connected = True
                    self._state.connecting = False
                    self._state.subscribed = True
                backoff = 1.0
                await disconnected.wait()
            except Exception as exc:
                with self._state.lock:
                    self._state.error = str(exc)
            finally:
                self._bleak_client = None
                with self._state.lock:
                    self._state.connected = False
                    self._state.connecting = False
                    self._state.subscribed = False
                with contextlib.suppress(Exception):
                    await client.disconnect()
            if generation != self._connect_generation:
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 10.0)

    def _on_notify(self, _sender, data: bytearray) -> None:
        raw = bytes(data)
        if len(raw) < 2:
            return
        response_code, reference = raw[0], raw[1]
        payload = raw[2:]
        if response_code == RESP_COMMAND:
            return
        if reference != REF_IMU_SUB:
            return
        now = time.monotonic()
        if response_code == RESP_DATA:
            batch = parse_imu6_payload(payload, now)
            if batch is None:
                self._partial = payload
                return
            self._partial = None
        elif response_code == RESP_DATA_PART2:
            if self._partial is None:
                return
            combined = self._partial + payload
            batch = parse_imu6_payload(combined, now)
            if batch is None:
                self._partial = combined
                return
            self._partial = None
        else:
            return
        with self._state.lock:
            self._state.last_data_monotonic_s = now
        try:
            self._queue.put_nowait(batch)
        except queue.Full:
            pass


class ScanThread(QThread):
    result = Signal(object)  # list[dict]
    failed = Signal(str)

    def __init__(self, client: MovesenseClient, parent=None) -> None:
        super().__init__(parent)
        self._client = client

    def run(self) -> None:
        try:
            devices = self._client.scan(SCAN_TIMEOUT_S)
            self.result.emit(devices)
        except Exception as exc:
            self.failed.emit(str(exc))


class IMUWorker(QThread):
    """Drain IMU batches and emit stillness on the GUI thread."""

    still_changed = Signal(bool)
    streaming = Signal()
    error = Signal(str)
    finished_clean = Signal()

    def __init__(self, client: MovesenseClient, address: str, name: Optional[str] = None, parent=None) -> None:
        super().__init__(parent)
        self._client = client
        self._address = address
        self._name = name
        self._stop = False
        self._mutex = QMutex()
        self.detector = StillnessDetector()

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
        self.detector.reset()
        try:
            self._client.connect(self._address, self._name)
        except Exception as exc:
            self.error.emit(f"IMU open failed: {exc}")
            self.finished_clean.emit()
            return
        last_still: Optional[bool] = None
        last_connected = False
        try:
            while not self._should_stop():
                batch = self._client.get_batch(0.05)
                if batch is not None:
                    still = self.detector.update(batch)
                    if still != last_still:
                        last_still = still
                        self.still_changed.emit(still)
                    st = self._client.status()
                    if st["connected"] and st.get("subscribed") and not last_connected:
                        last_connected = True
                        self.streaming.emit()
                else:
                    st = self._client.status()
                    if st.get("error") and not st.get("connecting") and not st.get("connected"):
                        # Transient connect errors retry in the BLE loop; surface once.
                        pass
            self._client.disconnect()
        finally:
            self.finished_clean.emit()
