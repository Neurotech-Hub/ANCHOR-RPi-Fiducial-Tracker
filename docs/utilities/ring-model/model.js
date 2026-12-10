// Physical model of the ANCHOR IR ring (emitter panel) and head-worn photodiode.
// Pure functions, no DOM, so it runs in the browser and under Node for checks.
//
// Frame: panel plane z = 0, ring centre at the origin, +y north, +x east (as seen
// from the detector), +z toward the detector. The detector sits nominally at
// (0, 0, D) with its normal pointing back at the panel, (0, 0, -1).

import {
  LEDS, LED_PARTS, PARTS, RING_RADIUS_MM, REFERENCE_LED, ledPositions,
} from '../shared/js/anchor-geometry.js';

const DEG = Math.PI / 180;

export const AXES = ['x', 'y', 'z', 'yaw', 'pitch'];
export const AXIS_UNITS = { x: 'mm', y: 'mm', z: 'mm', yaw: 'deg', pitch: 'deg', gain: '%' };

export const METRICS = {
  lateral: { label: 'Lateral (x, y)', unit: 'mm', axes: ['x', 'y'] },
  axial: { label: 'Axial (z)', unit: 'mm', axes: ['z'] },
  rotation: { label: 'Rotation (yaw, pitch)', unit: 'deg', axes: ['yaw', 'pitch'] },
  combined: { label: 'Combined (1 mm ~ 1 deg)', unit: '', axes: AXES },
};

export function defaultParams() {
  return {
    distanceMm: 300,
    ringRadiusMm: 50,
    ledPart: REFERENCE_LED,
    ledToeInDeg: 0,
    ledCurrentMa: PARTS.led.refCurrentMa,
    detHalfDeg: PARTS.detector.halfAngleDeg,
    detAreaMm2: PARTS.detector.areaMm2,
    detRelSens: PARTS.detector.relSensitivityAt850,
    // Detector pose relative to nominal (head motion).
    x: 0, y: 0, z: 0, yawDeg: 0, pitchDeg: 0, rollDeg: 0,
    pivotMm: 0,          // head rotation centre this far behind the detector (0 = rotate in place)
    noiseFloor: 5,       // counts, additive (dark-slot / ADC); measured on the filtered stream
    noiseCv: 0.03,       // fractional noise proportional to signal
    avgFrames: 1,        // independent frames averaged: sigma / sqrt(N)
    satCounts: 1500,     // channel amplitude ceiling before clipping
    minSnr: 3,           // weakest channel must exceed minSnr * noiseFloor to count as valid
    travelMm: 5,         // lateral head travel (+/-) that must stay within the valid signal range
    sweepMinMm: 30,
    sweepMaxMm: 1000,
    calCounts: 350,      // measured on-axis amplitude per LED on the current ring ...
    calDistanceMm: 300,  // ... at this distance (VSMY2853G, 50 mm, reference drive current)
    estimateGain: false, // treat overall LED/detector gain as unknown (drift)
    // Which axes are solved for jointly. A single photodiode sees, to first order,
    // only three patterns across the ring (uniform, cos, sin), so x/yaw and y/pitch
    // are confounded and 'all' is ill-conditioned near the axis.
    unknowns: 'xyz',     // 'xyz' | 'all' | 'single'
    metric: 'lateral',
  };
}

export const UNKNOWNS = {
  xyz: { label: 'Translation x, y, z', axes: ['x', 'y', 'z'] },
  all: { label: 'All five axes', axes: AXES },
  single: { label: 'Each axis alone', axes: [] },
};

/** Datasheet values for the selected ring LED. */
export function ledSpec(p) {
  return LED_PARTS[p.ledPart] || LED_PARTS[REFERENCE_LED];
}

/** Generalized Lambertian exponent so that cos^m(half) = 0.5. */
export function lambertExponent(halfDeg) {
  const c = Math.cos(Math.min(Math.max(halfDeg, 1), 89) * DEG);
  return -Math.LN2 / Math.log(c);
}

/** Angle (deg) where a cos^m pattern falls to `frac` of peak. */
export function patternAngleDeg(halfDeg, frac) {
  const m = lambertExponent(halfDeg);
  return Math.acos(frac ** (1 / m)) / DEG;
}

// ---- small vector / matrix helpers ------------------------------------------------------

const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const scale = (a, k) => [a[0] * k, a[1] * k, a[2] * k];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const norm = (a) => Math.hypot(a[0], a[1], a[2]);

function rotate(v, yawDeg, pitchDeg, rollDeg) {
  // R = Ry(yaw) * Rx(pitch) * Rz(roll), applied to a column vector.
  const [cy, sy] = [Math.cos(yawDeg * DEG), Math.sin(yawDeg * DEG)];
  const [cp, sp] = [Math.cos(pitchDeg * DEG), Math.sin(pitchDeg * DEG)];
  const [cr, sr] = [Math.cos(rollDeg * DEG), Math.sin(rollDeg * DEG)];
  let [x, y, z] = v;
  [x, y] = [cr * x - sr * y, sr * x + cr * y];
  [y, z] = [cp * y - sp * z, sp * y + cp * z];
  [x, z] = [cy * x + sy * z, -sy * x + cy * z];
  return [x, y, z];
}

/** Inverse of a symmetric positive (semi)definite matrix; null if singular. */
export function invert(A) {
  const n = A.length;
  const M = A.map((row, i) => [...row, ...row.map((_, j) => (i === j ? 1 : 0))]);
  const scaleRef = Math.max(...A.map((r, i) => Math.abs(r[i])), 1e-300);
  for (let c = 0; c < n; c++) {
    let p = c;
    for (let r = c + 1; r < n; r++) if (Math.abs(M[r][c]) > Math.abs(M[p][c])) p = r;
    if (Math.abs(M[p][c]) < scaleRef * 1e-12) return null;
    [M[c], M[p]] = [M[p], M[c]];
    const piv = M[c][c];
    for (let j = 0; j < 2 * n; j++) M[c][j] /= piv;
    for (let r = 0; r < n; r++) {
      if (r === c) continue;
      const f = M[r][c];
      if (f) for (let j = 0; j < 2 * n; j++) M[r][j] -= f * M[c][j];
    }
  }
  return M.map((row) => row.slice(n));
}

// ---- forward model ----------------------------------------------------------------------

/** Detector position and normal for a parameter set (pose applied about the head pivot). */
export function detectorPose(p) {
  const normal = rotate([0, 0, -1], p.yawDeg, p.pitchDeg, p.rollDeg);
  const pivot = [0, 0, p.distanceMm + p.pivotMm];
  const pos = add(add(pivot, scale(normal, p.pivotMm)), [p.x, p.y, p.z]);
  return { pos, normal };
}

/** LED emission axes, tilted toward the ring axis by the toe-in angle. */
export function ledAxes(p, positions = ledPositions(p.ringRadiusMm)) {
  const t = p.ledToeInDeg * DEG;
  return positions.map((q) => {
    const r = Math.hypot(q[0], q[1]);
    if (r < 1e-9 || t === 0) return [0, 0, 1];
    return [(-q[0] / r) * Math.sin(t), (-q[1] / r) * Math.sin(t), Math.cos(t)];
  });
}

/** Photocurrent (uA) each LED produces in the detector, before calibration to counts. */
function photocurrents(p) {
  const positions = ledPositions(p.ringRadiusMm);
  const axes = ledAxes(p, positions);
  const det = detectorPose(p);
  const led = ledSpec(p);
  const m = lambertExponent(led.halfAngleDeg);
  const n = lambertExponent(p.detHalfDeg);
  const ie = led.radiantIntensityMwSr * (p.ledCurrentMa / led.refCurrentMa);
  const resp = PARTS.detector.iraUaPerMwCm2 * p.detRelSens * (p.detAreaMm2 / PARTS.detector.areaMm2);

  return positions.map((pos, i) => {
    const v = sub(det.pos, pos);
    const r = norm(v);
    const cosT = Math.max(0, dot(v, axes[i]) / r);
    const cosP = Math.max(0, -dot(v, det.normal) / r);
    const rCm = r / 10;
    const irr = (ie * cosT ** m) / (rCm * rCm);        // mW/cm^2 at the detector, normal to the ray
    const iUa = resp * irr * cosP ** n;
    return {
      pos, axis: axes[i], r,
      thetaDeg: Math.acos(Math.min(1, cosT)) / DEG,
      psiDeg: Math.acos(Math.min(1, cosP)) / DEG,
      irrMwCm2: irr,
      iUa,
    };
  });
}

/**
 * Amplitude per uA (detector electronics gain), fitted so the measured ring
 * (VSMY2853G, 50 mm, no toe-in, reference drive current) reads calCounts on axis at
 * calDistanceMm. Held fixed while the LED part, ring or drive current change, so
 * those changes show up as real brightness differences.
 */
export function calibrationGain(p) {
  const ref = {
    ...p,
    ledPart: REFERENCE_LED,
    ringRadiusMm: RING_RADIUS_MM,
    ledToeInDeg: 0,
    ledCurrentMa: PARTS.led.refCurrentMa,
    distanceMm: p.calDistanceMm,
    x: 0, y: 0, z: 0, yawDeg: 0, pitchDeg: 0, rollDeg: 0,
  };
  const cur = photocurrents(ref);
  const mean = cur.reduce((a, c) => a + c.iUa, 0) / cur.length;
  return mean > 0 ? p.calCounts / mean : 0;
}

function signals(p, k) {
  return photocurrents(p).map((c) => c.iUa * k);
}

function sigmaOf(p, s) {
  return Math.sqrt(p.noiseFloor ** 2 + (p.noiseCv * s) ** 2) / Math.sqrt(Math.max(1, p.avgFrames));
}

/** Signal range check over the pose and the +/- travel box in x and y. */
function rangeCheck(p, k, S) {
  let maxS = Math.max(...S);
  let minS = Math.min(...S);
  if (p.travelMm > 0) {
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const s = signals({ ...p, x: p.x + dx * p.travelMm, y: p.y + dy * p.travelMm }, k);
      maxS = Math.max(maxS, ...s);
      minS = Math.min(minS, ...s);
    }
  }
  return { maxS, minS, saturated: maxS > p.satCounts, starved: minS < p.minSnr * p.noiseFloor };
}

const PERTURB = {
  x: (p, h) => ({ ...p, x: p.x + h }),
  y: (p, h) => ({ ...p, y: p.y + h }),
  z: (p, h) => ({ ...p, z: p.z + h }),
  yaw: (p, h) => ({ ...p, yawDeg: p.yawDeg + h }),
  pitch: (p, h) => ({ ...p, pitchDeg: p.pitchDeg + h }),
};

/** Full evaluation at the current pose: per-LED signals, Jacobian, Fisher, CRB, validity. */
export function evaluate(p, k = calibrationGain(p)) {
  const cur = photocurrents(p);
  const S = cur.map((c) => c.iUa * k);
  const sig = S.map((s) => sigmaOf(p, s));

  const h = 0.01;
  const cols = AXES.map((a) => {
    const up = signals(PERTURB[a](p, h), k);
    const dn = signals(PERTURB[a](p, -h), k);
    return up.map((u, i) => (u - dn[i]) / (2 * h));
  });
  const names = [...AXES];
  if (p.estimateGain) {
    cols.push(S.map((s) => s / 100)); // d S / d(gain %)
    names.push('gain');
  }

  const nP = names.length;
  const F = Array.from({ length: nP }, () => new Array(nP).fill(0));
  for (let i = 0; i < S.length; i++) {
    const w = 1 / (sig[i] * sig[i]);
    for (let a = 0; a < nP; a++) for (let b = 0; b < nP; b++) F[a][b] += cols[a][i] * cols[b][i] * w;
  }

  // Joint CRB over the chosen unknowns (+ gain); remaining axes get the
  // single-axis bound (that axis alone, everything else known).
  const single = (a) => (F[a][a] > 0 ? 1 / Math.sqrt(F[a][a]) : Infinity);
  const joint = [...(UNKNOWNS[p.unknowns] || UNKNOWNS.xyz).axes, ...(p.estimateGain ? ['gain'] : [])];
  const idx = joint.map((nm) => names.indexOf(nm));
  const Fj = idx.map((a) => idx.map((b) => F[a][b]));
  const C = idx.length ? invert(Fj) : null;
  const crb = {};
  const jointAxes = new Set();
  names.forEach((nm, a) => { crb[nm] = single(a); });
  if (idx.length) {
    joint.forEach((nm, j) => {
      crb[nm] = C && C[j][j] > 0 ? Math.sqrt(C[j][j]) : Infinity;
      jointAxes.add(nm);
    });
  }

  // Confusion: how much of a tilt (or gain change) the estimator would read as
  // translation. Weighted least-squares projection of one Jacobian column onto another.
  const W = sig.map((sv) => 1 / (sv * sv));
  const proj = (from, onto) => {
    const a = cols[names.indexOf(from)];
    const b = cols[names.indexOf(onto)];
    let num = 0; let den = 0; let aa = 0;
    for (let i = 0; i < a.length; i++) { num += W[i] * a[i] * b[i]; den += W[i] * b[i] * b[i]; aa += W[i] * a[i] * a[i]; }
    const kappa = den > 0 ? num / den : NaN;
    const explained = aa > 0 && den > 0 ? (num * num) / (aa * den) : NaN;
    return { kappa, explained };
  };
  const yawAsX = proj('yaw', 'x');
  const pitchAsY = proj('pitch', 'y');
  const confusion = {
    yawToX: yawAsX.kappa,           // mm of apparent x per deg of yaw
    pitchToY: pitchAsY.kappa,       // mm of apparent y per deg of pitch
    yawExplained: yawAsX.explained, // 1 = indistinguishable
    pitchExplained: pitchAsY.explained,
    gainToZ: (() => {               // mm of apparent z per 1 % gain change
      const col = S.map((s) => s / 100);
      const b = cols[names.indexOf('z')];
      let num = 0; let den = 0;
      for (let i = 0; i < b.length; i++) { num += W[i] * col[i] * b[i]; den += W[i] * b[i] * b[i]; }
      return den > 0 ? num / den : NaN;
    })(),
  };
  const corr = { xYaw: confusion.yawExplained, yPitch: confusion.pitchExplained };

  const maxS = Math.max(...S);
  const minS = Math.min(...S);
  const range = rangeCheck(p, k, S);
  const { saturated, starved } = range;

  const det = detectorPose(p);
  const leds = cur.map((c, i) => ({
    ...LEDS[i], ...c, counts: S[i], sigma: sig[i], snr: S[i] / sig[i],
  }));

  return {
    k, leds, det, S, J: cols, F, names, crb, jointAxes, corr, confusion,
    maxS, minS, range, saturated, starved, valid: !saturated && !starved,
    score: metricScore(p.metric, crb),
  };
}

export function metricScore(metric, crb) {
  const axes = (METRICS[metric] || METRICS.lateral).axes;
  const sq = axes.reduce((a, ax) => a + crb[ax] ** 2, 0) / axes.length;
  return Math.sqrt(sq);
}

/** Sweeps panel distance, holding the rest of the parameters fixed. */
export function sweepDistance(p, { dMin = p.sweepMinMm ?? 30, dMax = p.sweepMaxMm ?? 1000, n = 140 } = {}) {
  const k = calibrationGain(p);
  if (!(dMax > dMin)) dMax = dMin * 2;
  const ds = [];
  for (let i = 0; i < n; i++) {
    const t = i / (n - 1);
    ds.push(Math.round(dMin * (dMax / dMin) ** t * 10) / 10);
  }
  const rows = ds.map((d) => {
    const e = evaluate({ ...p, distanceMm: d }, k);
    return {
      d, S: e.S, crb: e.crb, score: e.score, valid: e.valid,
      saturated: e.saturated, starved: e.starved, confusion: e.confusion,
    };
  });

  const finite = rows.filter((r) => Number.isFinite(r.score));
  const pool = finite.filter((r) => r.valid);
  const best = (pool.length ? pool : finite).reduce((b, r) => (r.score < b.score ? r : b), (pool.length ? pool : finite)[0]);

  const validRanges = [];
  let start = null;
  rows.forEach((r, i) => {
    if (r.valid && start == null) start = r.d;
    if ((!r.valid || i === rows.length - 1) && start != null) {
      validRanges.push([start, r.valid ? r.d : rows[i - 1].d]);
      start = null;
    }
  });

  return { rows, best: best ? { ...best, inValidBand: !!pool.length } : null, validRanges, k };
}
