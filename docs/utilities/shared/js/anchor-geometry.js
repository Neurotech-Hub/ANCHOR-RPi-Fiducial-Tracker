// ANCHOR_IR-ring_v1-0 emitter layout and part data. Mirrors
// arduino/ir_tracking_gui_v2/geometry.py; keep the two in step.
//
// Coordinates: panel plane z = 0, ring centre at the origin, +y = north,
// +x = east as seen from the detector (facing the panel), +z toward the detector.

export const RING_RADIUS_MM = 50;

/** Firmware slot order F1..F6 -> diode refdes, MCU gate, and angle (deg, from north, clockwise). */
export const LEDS = [
  { slot: 'F1', ref: 'D1', gate: 'PA08', angleDeg: 60 },
  { slot: 'F2', ref: 'D8', gate: 'PA11', angleDeg: 120 },
  { slot: 'F3', ref: 'D4', gate: 'PA12', angleDeg: 180 },
  { slot: 'F4', ref: 'D9', gate: 'PA18', angleDeg: 240 },
  { slot: 'F5', ref: 'D7', gate: 'PA22', angleDeg: 300 },
  { slot: 'F6', ref: 'D10', gate: 'PB10', angleDeg: 0 },
];

/** LED positions (mm) on the panel plane for a given ring radius. */
export function ledPositions(radiusMm = RING_RADIUS_MM) {
  return LEDS.map((led) => {
    const a = (led.angleDeg * Math.PI) / 180;
    return [radiusMm * Math.sin(a), radiusMm * Math.cos(a), 0];
  });
}

/** Candidate ring LEDs. VSMY2853G is the part on ANCHOR_IR-ring_v1-0 (the measured ring). */
export const LED_PARTS = {
  VSMY2853G: {
    name: 'Vishay VSMY2853G',
    label: 'VSMY2853G (current ring)',
    datasheet: 'https://www.vishay.com/docs/83480/vsmy2853rg.pdf',
    halfAngleDeg: 28,            // angle of half intensity
    radiantIntensityMwSr: 50,    // typ. at IF = 100 mA, tp = 20 ms
    refCurrentMa: 100,
    wavelengthNm: 850,
    packageNote: 'SMD',
  },
  TSHG6200: {
    name: 'Vishay TSHG6200',
    label: 'TSHG6200 (±10°, 5 mm)',
    datasheet: 'https://www.vishay.com/docs/81078/tshg6200.pdf',
    halfAngleDeg: 10,
    radiantIntensityMwSr: 230,   // typ. at IF = 100 mA, tp = 20 ms (rev 2.1; min 100, max 420)
    refCurrentMa: 100,
    wavelengthNm: 850,
    packageNote: 'T-1¾ (5 mm) through-hole',
  },
};

export const REFERENCE_LED = 'VSMY2853G';

export const PARTS = {
  led: LED_PARTS[REFERENCE_LED],
  detector: {
    name: 'Vishay VEMD5110X01',
    datasheet: 'https://www.vishay.com/docs/84204/vemd5110x01.pdf',
    halfAngleDeg: 65,            // angle of half sensitivity
    areaMm2: 7.5,                // radiant sensitive area
    iraUaPerMwCm2: 48,           // reverse light current at 1 mW/cm^2, 950 nm
    // Read off Fig. 6 (relative spectral sensitivity); the daylight filter's
    // 50 % edge is at 790 nm, so 850 nm sits on the rising slope. Estimate.
    relSensitivityAt850: 0.6,
  },
};
