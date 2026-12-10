"""Physical IR-ring layout for ANCHOR_IR-ring_v1-0 (detector-facing view).

Netlist: ANCHOR_IR-ring_v1-0.net
Firmware slot order LED1..LED6 matches IR_Emitter_v2 / IR_Detector_v2.

MCU gate → series R → MOSFET → IR diode:

| Slot | MCU  | Net        | Gate R | FET | Diode |
|------|------|------------|--------|-----|-------|
| LED1 | PA08 | /IR_LED_1  | R1     | Q3  | D1    |
| LED2 | PA11 | /D0/RX     | R12    | Q6  | D8    |
| LED3 | PA12 | /IR_LED_3  | R4     | Q4  | D4    |
| LED4 | PA18 | /D10       | R15    | Q7  | D9    |
| LED5 | PA22 | /IR_LED_5  | R9     | Q5  | D7    |
| LED6 | PB10 | /IR_LED_6  | R18    | Q8  | D10   |

Geometry (detector looking at the ring): D10 at north, then clockwise
D1, D8, D4, D9, D7. Equal spacing on a 50 mm radius.
"""

from __future__ import annotations

import math
from typing import List, Tuple


RING_RADIUS_MM = 50.0

# Firmware channel index 0..5 → board diode refdes.
DIODE_REFS = ("D1", "D8", "D4", "D9", "D7", "D10")

# Clockwise from north (detector-facing): diode → (slot_index, angle_deg_from_N_CW)
CLOCKWISE_FROM_NORTH: Tuple[Tuple[str, int, float], ...] = (
    ("D10", 5, 0.0),
    ("D1", 0, 60.0),
    ("D8", 1, 120.0),
    ("D4", 2, 180.0),
    ("D9", 3, 240.0),
    ("D7", 4, 300.0),
)


def ring_xy_mm() -> List[Tuple[float, float]]:
    """Return (x_mm, y_mm) per firmware channel index, +Y = north, +X = east."""
    pts = [(0.0, 0.0)] * 6
    for _ref, idx, ang_cw_deg in CLOCKWISE_FROM_NORTH:
        rad = math.radians(ang_cw_deg)
        # From north, clockwise: x = r sinθ, y = r cosθ (y north).
        pts[idx] = (
            RING_RADIUS_MM * math.sin(rad),
            RING_RADIUS_MM * math.cos(rad),
        )
    return pts


def _abs_centroid(
    amps: Tuple[float, ...],
    xy: List[Tuple[float, float]],
) -> Tuple[float, float]:
    """Amplitude-weighted centroid (weight = max(amp, 0))."""
    wx = 0.0
    wy = 0.0
    wsum = 0.0
    for i, (x, y) in enumerate(xy):
        w = max(amps[i], 0.0)
        if w <= 0.0:
            continue
        wx += w * x
        wy += w * y
        wsum += w
    if wsum <= 1e-12:
        return 0.0, 0.0
    return wx / wsum, wy / wsum


def centroid_from_zero(
    amps: Tuple[float, ...],
    zero: Tuple[float, ...],
    xy: List[Tuple[float, float]],
) -> Tuple[float, float]:
    """Displacement of the absolute-weighted centroid from the Zero centroid.

    Using amp/zero ratios lets near-dark LEDs (noise-floor channels) yank the
    point around. Absolute weights keep strong LEDs dominant; subtracting the
    Zero centroid keeps the marker at the origin right after Zero.
    """
    cx, cy = _abs_centroid(amps, xy)
    zx, zy = _abs_centroid(zero, xy)
    return cx - zx, cy - zy
