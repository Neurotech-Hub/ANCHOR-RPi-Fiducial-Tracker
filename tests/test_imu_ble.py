"""GATT SensorData protocol parsing (no bluetooth required)."""

import struct

import numpy as np

from headtrack.imu.ble import (
    CMD_SUBSCRIBE,
    CMD_UNSUBSCRIBE,
    REF_IMU_SUB,
    build_subscribe_command,
    build_unsubscribe_command,
    parse_imu6_payload,
)


def make_payload(timestamp_ms: int, acc: list[list[float]], gyro: list[list[float]]) -> bytes:
    """SBEM IMU6 payload: uint32 ts + acc floats + gyro floats (LE)."""
    out = struct.pack("<I", timestamp_ms)
    for sample in acc:
        out += struct.pack("<fff", *sample)
    for sample in gyro:
        out += struct.pack("<fff", *sample)
    return out


def test_subscribe_command_format():
    cmd = build_subscribe_command("/Meas/IMU6/52")
    assert cmd[0] == CMD_SUBSCRIBE
    assert cmd[1] == REF_IMU_SUB
    assert cmd[2:] == b"/Meas/IMU6/52"

    uns = build_unsubscribe_command()
    assert uns == bytes([CMD_UNSUBSCRIBE, REF_IMU_SUB])


def test_parse_single_sample():
    payload = make_payload(1000, [[0.1, 9.8, 0.2]], [[1.0, -2.0, 3.0]])
    batch = parse_imu6_payload(payload, received_monotonic_s=5.0)
    assert batch is not None
    assert batch.sensor_timestamp_ms == 1000
    assert batch.received_monotonic_s == 5.0
    assert batch.acc.shape == (1, 3)
    assert batch.gyro.shape == (1, 3)
    np.testing.assert_allclose(batch.acc[0], [0.1, 9.8, 0.2], rtol=1e-6)
    np.testing.assert_allclose(batch.gyro[0], [1.0, -2.0, 3.0], rtol=1e-6)


def test_parse_multi_sample():
    acc = [[0.0, 9.8, 0.0], [0.1, 9.7, 0.0], [0.2, 9.6, 0.0], [0.3, 9.5, 0.0]]
    gyro = [[10.0, 0.0, 0.0], [11.0, 0.0, 0.0], [12.0, 0.0, 0.0], [13.0, 0.0, 0.0]]
    payload = make_payload(2000, acc, gyro)
    batch = parse_imu6_payload(payload, 0.0)
    assert batch is not None
    assert batch.acc.shape == (4, 3)
    assert batch.gyro.shape == (4, 3)
    # Arrays are consecutive (all acc then all gyro), never interleaved.
    np.testing.assert_allclose(batch.acc[3], [0.3, 9.5, 0.0], rtol=1e-6)
    np.testing.assert_allclose(batch.gyro[0], [10.0, 0.0, 0.0], rtol=1e-6)


def test_parse_incomplete_payload_returns_none():
    payload = make_payload(3000, [[0.0, 9.8, 0.0]], [[0.0, 0.0, 1.0]])
    # Truncated mid-float: not a whole number of samples -> None (caller
    # buffers and waits for DATA_PART2).
    assert parse_imu6_payload(payload[:-5], 0.0) is None
    # Too short entirely.
    assert parse_imu6_payload(b"\x00\x01", 0.0) is None
    # Concatenating the remainder (as the DATA_PART2 path does) parses.
    combined = payload[:-5] + payload[-5:]
    assert parse_imu6_payload(combined, 0.0) is not None
