"""Movesense GATT SensorData Protocol (GSP) client over BLE.

Movesense sensors with stock firmware >= 2.3 expose the GSP service: a write
characteristic for commands and a notify characteristic for responses and
subscription data (Movesense document GD-77). We subscribe to
``/Meas/IMU6/<rate>`` which streams synchronized accelerometer + gyroscope
samples as SBEM-encoded notifications.

The client runs an asyncio event loop (bleak) in a dedicated thread and
exposes a small synchronous facade — scan / connect / disconnect / status —
plus a bounded queue of parsed :class:`IMUBatch` objects that the IMU
tracking engine drains from its own worker thread. Connections are retried
with backoff until ``disconnect()`` is called, so a sensor that drops out
mid-session reappears without provider intervention.

Works on macOS (CoreBluetooth) and Raspberry Pi / Linux (BlueZ) via bleak.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import queue
import struct
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from ..config import IMUConfig

log = logging.getLogger(__name__)

# GSP service / characteristic UUIDs (fixed for all Movesense sensors).
GSP_SERVICE_UUID = "34802252-7185-4d5d-b431-630e7050e8f0"
GSP_WRITE_UUID = "34800001-7185-4d5d-b431-630e7050e8f0"
GSP_NOTIFY_UUID = "34800002-7185-4d5d-b431-630e7050e8f0"

# GSP command codes.
CMD_HELLO = 0
CMD_SUBSCRIBE = 1
CMD_UNSUBSCRIBE = 2
CMD_GET = 4

# GSP response codes.
RESP_COMMAND = 1
RESP_DATA = 2
RESP_DATA_PART2 = 3

# Client-chosen reference codes (must be unique until unsubscribed).
REF_IMU_SUB = 99
REF_HELLO = 1
REF_BATTERY = 2

FLOAT_SIZE = 4
IMU6_FLOATS_PER_SAMPLE = 6  # acc xyz + gyro xyz


@dataclass
class IMUBatch:
    """One parsed IMU6 data notification (n synchronized acc+gyro samples)."""

    received_monotonic_s: float
    sensor_timestamp_ms: int
    acc: np.ndarray   # (n, 3) m/s^2
    gyro: np.ndarray  # (n, 3) deg/s


def build_subscribe_command(resource_path: str, reference: int = REF_IMU_SUB) -> bytes:
    """SUBSCRIBE command packet: [cmd, ref] + resource path (utf-8)."""
    return bytes([CMD_SUBSCRIBE, reference]) + resource_path.encode("utf-8")


def build_unsubscribe_command(reference: int = REF_IMU_SUB) -> bytes:
    return bytes([CMD_UNSUBSCRIBE, reference])


def parse_imu6_payload(payload: bytes, received_monotonic_s: float) -> IMUBatch | None:
    """Parse an IMU6 SBEM data payload: uint32 timestamp (ms, little endian)
    followed by n*3 float32 acc samples then n*3 float32 gyro samples.

    Returns None when the payload length is not a whole number of samples
    (caller may be waiting for a DATA_PART2 continuation).
    """
    if len(payload) < 4 + FLOAT_SIZE * IMU6_FLOATS_PER_SAMPLE:
        return None
    body = len(payload) - 4
    if body % (FLOAT_SIZE * IMU6_FLOATS_PER_SAMPLE) != 0:
        return None
    (timestamp_ms,) = struct.unpack_from("<I", payload, 0)
    n = body // (FLOAT_SIZE * IMU6_FLOATS_PER_SAMPLE)
    floats = np.frombuffer(payload, dtype="<f4", offset=4, count=n * IMU6_FLOATS_PER_SAMPLE)
    acc = floats[: n * 3].reshape(n, 3).astype(np.float64)
    gyro = floats[n * 3 :].reshape(n, 3).astype(np.float64)
    return IMUBatch(
        received_monotonic_s=received_monotonic_s,
        sensor_timestamp_ms=int(timestamp_ms),
        acc=acc,
        gyro=gyro,
    )


@dataclass
class _ClientState:
    """Mutable status shared between the BLE loop and the sync facade."""

    connected: bool = False
    connecting: bool = False
    subscribed: bool = False
    device_name: str | None = None
    device_address: str | None = None
    rate_hz: int = 52
    last_data_monotonic_s: float | None = None
    packets: int = 0
    dropped_batches: int = 0
    reconnects: int = 0
    error: str | None = None
    serial: str | None = None
    firmware: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class MovesenseClient:
    """Threaded BLE client streaming /Meas/IMU6 from one Movesense sensor."""

    def __init__(self, config: IMUConfig, queue_size: int = 256):
        self._cfg = config
        self._queue: queue.Queue[IMUBatch] = queue.Queue(maxsize=queue_size)
        self._state = _ClientState(rate_hz=int(config.sample_rate_hz))
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._target_address: str | None = None
        self._target_name: str | None = None
        self._connect_generation = 0  # invalidates stale reconnect loops
        self._connect_task: asyncio.Task | None = None
        self._partial: bytes | None = None  # DATA awaiting DATA_PART2
        self._hello_event: asyncio.Event | None = None
        self._command_status: dict[int, int] = {}

    # ------------------------------------------------------------------
    # Lifecycle (called from the engine thread)
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        ready = threading.Event()

        def run() -> None:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            ready.set()
            self._loop.run_forever()
            # Drain pending tasks on shutdown.
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            with contextlib.suppress(Exception):
                self._loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            self._loop.close()

        self._thread = threading.Thread(target=run, name="movesense-ble", daemon=True)
        self._thread.start()
        ready.wait(timeout=5)
        # Auto-connect when the config pins a device address.
        if self._cfg.device_address:
            self.connect(self._cfg.device_address, self._cfg.device_name or None)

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

    # ------------------------------------------------------------------
    # Facade (called from web/engine threads)
    # ------------------------------------------------------------------

    def scan(self, timeout_s: float | None = None) -> list[dict]:
        """Blocking scan for Movesense devices; returns [{name, address, rssi}]."""
        if self._loop is None:
            raise RuntimeError("BLE client not started")
        timeout = timeout_s or self._cfg.scan_timeout_s
        future = asyncio.run_coroutine_threadsafe(self._scan(timeout), self._loop)
        return future.result(timeout=timeout + 10)

    def connect(self, address: str, name: str | None = None) -> None:
        """Set the target device; the BLE loop connects and auto-reconnects."""
        if self._loop is None:
            raise RuntimeError("BLE client not started")
        self._target_address = address
        self._target_name = name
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
        """Clear the target and drop any live connection."""
        self._target_address = None
        self._target_name = None
        self._connect_generation += 1
        if self._loop is not None:
            asyncio.run_coroutine_threadsafe(self._disconnect_current(), self._loop)

    def set_sample_rate(self, rate_hz: int) -> None:
        """Change the IMU6 stream rate (resubscribes when connected)."""
        with self._state.lock:
            self._state.rate_hz = int(rate_hz)
        if self._loop is not None and self._target_address is not None:
            asyncio.run_coroutine_threadsafe(self._resubscribe(), self._loop)

    def get_batch(self, timeout_s: float = 0.05) -> IMUBatch | None:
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
                "rate_hz": s.rate_hz,
                "last_sample_age_ms": age_ms,
                "packets": s.packets,
                "dropped_batches": s.dropped_batches,
                "reconnects": s.reconnects,
                "serial": s.serial,
                "firmware": s.firmware,
                "error": s.error,
            }

    # ------------------------------------------------------------------
    # BLE loop internals (run on the asyncio thread)
    # ------------------------------------------------------------------

    async def _scan(self, timeout_s: float) -> list[dict]:
        from bleak import BleakScanner  # noqa: PLC0415 — lazy so tests import without BLE

        name_filter = (self._cfg.device_name or "").lower()
        found: dict[str, dict] = {}
        devices = await BleakScanner.discover(timeout=timeout_s, return_adv=True)
        for device, adv in devices.values():
            name = device.name or adv.local_name or ""
            if "movesense" not in name.lower():
                continue
            if name_filter and name_filter not in name.lower():
                continue
            found[device.address] = {
                "name": name,
                "address": device.address,
                "rssi": adv.rssi,
            }
        return sorted(found.values(), key=lambda d: -(d["rssi"] or -999))

    async def _disconnect_current(self) -> None:
        client = getattr(self, "_bleak_client", None)
        self._bleak_client = None
        with self._state.lock:
            self._state.connected = False
            self._state.connecting = False
            self._state.subscribed = False
        if client is not None:
            with contextlib.suppress(Exception):
                await client.disconnect()

    async def _resubscribe(self) -> None:
        client = getattr(self, "_bleak_client", None)
        if client is None or not client.is_connected:
            return
        with self._state.lock:
            rate = self._state.rate_hz
        with contextlib.suppress(Exception):
            await client.write_gatt_char(
                GSP_WRITE_UUID, build_unsubscribe_command(), response=True
            )
        await client.write_gatt_char(
            GSP_WRITE_UUID, build_subscribe_command(f"/Meas/IMU6/{rate}"), response=True
        )
        log.info("movesense: resubscribed /Meas/IMU6/%d", rate)

    async def _connection_loop(self, address: str, generation: int) -> None:
        """Connect and stream; retry with backoff until superseded."""
        from bleak import BleakClient  # noqa: PLC0415

        backoff = 1.0
        first_attempt = True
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
                # HELLO fills serial/firmware in status (best effort).
                with contextlib.suppress(Exception):
                    await client.write_gatt_char(
                        GSP_WRITE_UUID, bytes([CMD_HELLO, REF_HELLO]), response=True
                    )
                with self._state.lock:
                    rate = self._state.rate_hz
                await client.write_gatt_char(
                    GSP_WRITE_UUID,
                    build_subscribe_command(f"/Meas/IMU6/{rate}"),
                    response=True,
                )
                with self._state.lock:
                    self._state.connected = True
                    self._state.connecting = False
                    self._state.subscribed = True
                    if not first_attempt:
                        self._state.reconnects += 1
                log.info(
                    "movesense: connected %s, streaming /Meas/IMU6/%d", address, rate
                )
                backoff = 1.0
                first_attempt = False
                await disconnected.wait()
                log.warning("movesense: disconnected from %s", address)
            except Exception as e:
                with self._state.lock:
                    self._state.error = str(e)
                log.warning("movesense: connect to %s failed: %s", address, e)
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
        """Notification handler: command responses and IMU6 data packets."""
        raw = bytes(data)
        if len(raw) < 2:
            return
        response_code, reference = raw[0], raw[1]
        payload = raw[2:]
        if response_code == RESP_COMMAND:
            self._handle_command_response(reference, payload)
            return
        if reference != REF_IMU_SUB:
            return
        now = time.monotonic()
        if response_code == RESP_DATA:
            batch = parse_imu6_payload(payload, now)
            if batch is None:
                self._partial = payload  # wait for DATA_PART2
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
            self._state.packets += 1
            self._state.last_data_monotonic_s = now
        try:
            self._queue.put_nowait(batch)
        except queue.Full:
            with self._state.lock:
                self._state.dropped_batches += 1

    def _handle_command_response(self, reference: int, payload: bytes) -> None:
        if reference == REF_HELLO and len(payload) > 1:
            # [version u8] serial\0 product\0 mac\0 app\0 appversion\0
            try:
                parts = payload[1:].split(b"\x00")
                strings = [p.decode("utf-8", errors="replace") for p in parts if p]
                with self._state.lock:
                    if len(strings) >= 1:
                        self._state.serial = strings[0]
                    if len(strings) >= 5:
                        self._state.firmware = f"{strings[3]} {strings[4]}"
            except Exception:  # pragma: no cover - defensive
                pass
            return
        if len(payload) >= 2:
            (status,) = struct.unpack_from("<H", payload, 0)
            self._command_status[reference] = status
            if reference == REF_IMU_SUB and status >= 400:
                with self._state.lock:
                    self._state.error = f"subscribe failed (HTTP {status})"
                log.error("movesense: SUBSCRIBE rejected with status %d", status)
