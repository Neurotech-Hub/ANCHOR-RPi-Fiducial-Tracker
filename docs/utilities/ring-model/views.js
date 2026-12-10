// SVG views of the ring model: side (y-z), top (x-z) and detector-eye. No dependencies.
// LED colors come from CSS custom properties --led-1 .. --led-6.

import { patternAngleDeg, ledSpec, AXES, AXIS_UNITS } from './model.js';
import { lineChart } from '../shared/js/charts.js';

const NS = 'http://www.w3.org/2000/svg';
const DEG = Math.PI / 180;

function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null && v !== false) el.setAttribute(k, v);
  for (const c of children.flat()) if (c != null && c !== false) el.append(c instanceof Node ? c : String(c));
  return el;
}

const ledColor = (i) => `var(--led-${i + 1})`;
const f1 = (v) => v.toFixed(1);

function rot2(v, a) {
  const c = Math.cos(a); const sn = Math.sin(a);
  return [v[0] * c - v[1] * sn, v[0] * sn + v[1] * c];
}

/**
 * Side (plane 'yz') or top (plane 'xz') view. Horizontal axis is z (panel at the
 * left, detector to the right); vertical axis is y (side) or x (top).
 * Scale always fits every LED and the detector, at any panel distance.
 */
export function planeView(ev, p, plane = 'yz') {
  const W = 640;
  const H = 300;
  const padL = 56;  // room for LED labels on the panel
  const padR = 18;
  const padT = 36;
  const padB = 28;  // room for the D dimension
  const lat = plane === 'yz' ? 1 : 0;
  const latName = plane === 'yz' ? 'y (north)' : 'x (east)';
  const det = ev.det;
  const pivotZ = p.pivotMm > 0 ? p.distanceMm + p.pivotMm + p.z : det.pos[2];
  const pivotLat = lat === 1 ? p.y : p.x;

  // Fit every LED, the detector, and the pivot into the frame at any D.
  const latVals = ev.leds.map((led) => led.pos[lat]).concat(det.pos[lat], pivotLat, 0);
  const latMax = Math.max(...latVals.map(Math.abs), p.ringRadiusMm, 8);
  const latLo = -latMax * 1.2;
  const latHi = latMax * 1.2;
  const zMax = Math.max(det.pos[2], pivotZ, p.distanceMm, 40);
  const zLo = -Math.max(0.12 * zMax, 12);
  const zHi = zMax * 1.12 + 12;

  const k = Math.min((W - padL - padR) / (zHi - zLo), (H - padT - padB) / (latHi - latLo));
  const ox = padL + ((W - padL - padR) - (zHi - zLo) * k) / 2;
  const oy = padT + ((H - padT - padB) - (latHi - latLo) * k) / 2;
  const X = (z) => ox + (z - zLo) * k;
  const Y = (l) => oy + (latHi - l) * k;
  const latHalf = (latHi - latLo) / 2;

  const root = s('svg', { class: 'ring-view', viewBox: `0 0 ${W} ${H}`, role: 'img' });
  const clipId = `clip-${plane}`;
  root.append(s('defs', null, s('clipPath', { id: clipId }, s('rect', { x: 0, y: 0, width: W, height: H }))));
  const g = s('g', { 'clip-path': `url(#${clipId})` });
  root.append(g);

  g.append(s('line', { x1: X(zLo), x2: X(zHi), y1: Y(0), y2: Y(0), class: 'axis' }));

  const ledHalf = ledSpec(p).halfAngleDeg;
  const halfA = ledHalf * DEG;
  const tenA = patternAngleDeg(ledHalf, 0.1) * DEG;
  const reach = Math.max(zHi - zLo, latHi - latLo) * 1.4;
  const beams = s('g', { class: 'beams' });
  const rays = s('g', { class: 'rays' });
  const maxS = Math.max(...ev.S, 1e-9);

  ev.leds.forEach((led, i) => {
    const p0 = [led.pos[2], led.pos[lat]];
    const ax = [led.axis[2], led.axis[lat]];
    const n = Math.hypot(ax[0], ax[1]) || 1;
    const a2 = [ax[0] / n, ax[1] / n];
    const cone = (ang) => {
      const l = rot2(a2, ang); const r = rot2(a2, -ang);
      return `M${f1(X(p0[0]))},${f1(Y(p0[1]))}L${f1(X(p0[0] + l[0] * reach))},${f1(Y(p0[1] + l[1] * reach))}` +
        `L${f1(X(p0[0] + r[0] * reach))},${f1(Y(p0[1] + r[1] * reach))}Z`;
    };
    beams.append(s('path', { d: cone(halfA), class: 'beam', style: `fill:${ledColor(i)}` }));
    for (const sign of [1, -1]) {
      const e = rot2(a2, sign * tenA);
      beams.append(s('line', {
        x1: X(p0[0]), y1: Y(p0[1]), x2: X(p0[0] + e[0] * reach), y2: Y(p0[1] + e[1] * reach),
        class: 'beam-edge', style: `stroke:${ledColor(i)}`,
      }));
    }
    const frac = ev.S[i] / maxS;
    rays.append(s('line', {
      x1: X(p0[0]), y1: Y(p0[1]), x2: X(det.pos[2]), y2: Y(det.pos[lat]),
      class: 'ray', style: `stroke:${ledColor(i)};stroke-width:${(0.6 + 3.2 * frac).toFixed(2)};opacity:${(0.25 + 0.75 * frac).toFixed(2)}`,
    }));
  });
  g.append(beams, rays);

  const panelHalf = Math.max(p.ringRadiusMm * 1.15, latMax * 1.05);
  g.append(s('line', { x1: X(0), x2: X(0), y1: Y(-panelHalf), y2: Y(panelHalf), class: 'panel' }));
  ev.leds.forEach((led, i) => {
    g.append(s('circle', { cx: X(led.pos[2]), cy: Y(led.pos[lat]), r: 4.2, class: 'led-dot', style: `fill:${ledColor(i)}` }));
  });
  const seen = new Map();
  ev.leds.forEach((led) => {
    const key = Math.round(led.pos[lat]);
    seen.set(key, [...(seen.get(key) || []), led.ref]);
  });
  for (const [l, refs] of seen) {
    g.append(s('text', { x: X(0) - 8, y: Y(l) + 4, 'text-anchor': 'end', class: 'view-label' }, refs.join('/')));
  }

  // Detector: package as a short bar across its normal, plus acceptance cone.
  const dn = [det.normal[2], det.normal[lat]];
  const dl = Math.hypot(dn[0], dn[1]) || 1;
  const nrm = [dn[0] / dl, dn[1] / dl];
  const across = [-nrm[1], nrm[0]];
  const half = Math.max(6 / k, 3);
  const dp = [det.pos[2], det.pos[lat]];
  const accA = p.detHalfDeg * DEG;
  const accLen = Math.min((zHi - zLo) * 0.35, Math.max(p.distanceMm * 0.4, 40));
  for (const sign of [1, -1]) {
    const e = rot2(nrm, sign * accA);
    g.append(s('line', {
      x1: X(dp[0]), y1: Y(dp[1]), x2: X(dp[0] + e[0] * accLen), y2: Y(dp[1] + e[1] * accLen), class: 'accept',
    }));
  }
  g.append(s('line', {
    x1: X(dp[0] + across[0] * half), y1: Y(dp[1] + across[1] * half),
    x2: X(dp[0] - across[0] * half), y2: Y(dp[1] - across[1] * half), class: 'detector',
  }));
  if (p.pivotMm > 0) {
    const pv = [pivotZ, pivotLat];
    g.append(s('line', { x1: X(pv[0]), y1: Y(pv[1]), x2: X(dp[0]), y2: Y(dp[1]), class: 'pivot-arm' }));
    g.append(s('circle', { cx: X(pv[0]), cy: Y(pv[1]), r: 3.5, class: 'pivot' }));
  }

  // Distance dimension.
  const yDim = H - 12;
  g.append(s('line', { x1: X(0), x2: X(p.distanceMm), y1: yDim, y2: yDim, class: 'dim' }));
  g.append(s('line', { x1: X(0), x2: X(0), y1: yDim - 5, y2: yDim + 5, class: 'dim' }));
  g.append(s('line', { x1: X(p.distanceMm), x2: X(p.distanceMm), y1: yDim - 5, y2: yDim + 5, class: 'dim' }));
  g.append(s('text', { x: (X(0) + X(p.distanceMm)) / 2, y: yDim - 5, 'text-anchor': 'middle', class: 'view-label' }, `D = ${Math.round(p.distanceMm)} mm`));

  root.append(s('text', { x: 8, y: 16, class: 'view-label strong' }, plane === 'yz' ? 'Side view (y-z)' : 'Top view (x-z)'));
  root.append(s('text', { x: 8, y: 30, class: 'view-label' }, `vertical: ${latName}, ±${Math.round(latHalf)} mm shown`));
  return root;
}

/** The ring as seen from the detector, in degrees off the detector boresight. */
export function eyeView(ev, p) {
  const W = 360;
  const H = 360;
  const pad = 28;
  const det = ev.det;
  const fwd = det.normal;
  const yawR = p.yawDeg * DEG; const pitR = p.pitchDeg * DEG; const rolR = p.rollDeg * DEG;
  // Basis vectors for the detector image: rotate world +x (right) and +y (up).
  const rotate = (v) => {
    let [x, y, z] = v;
    [x, y] = [Math.cos(rolR) * x - Math.sin(rolR) * y, Math.sin(rolR) * x + Math.cos(rolR) * y];
    [y, z] = [Math.cos(pitR) * y - Math.sin(pitR) * z, Math.sin(pitR) * y + Math.cos(pitR) * z];
    [x, z] = [Math.cos(yawR) * x + Math.sin(yawR) * z, -Math.sin(yawR) * x + Math.cos(yawR) * z];
    return [x, y, z];
  };
  const right = rotate([1, 0, 0]);
  const up = rotate([0, 1, 0]);
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

  const pts = ev.leds.map((led) => {
    const v = [led.pos[0] - det.pos[0], led.pos[1] - det.pos[1], led.pos[2] - det.pos[2]];
    const fz = dot(v, fwd);
    // Behind the detector plane: still plot, but keep a finite angle for framing.
    const depth = Math.max(Math.abs(fz), 1e-6) * Math.sign(fz || 1);
    return [Math.atan2(dot(v, right), depth) / DEG, Math.atan2(dot(v, up), depth) / DEG];
  });
  const maxS = Math.max(...ev.S, 1e-9);
  // Include LED spot radius + label offset so no LED is clipped at short D.
  const spotR = pts.map((_, i) => 4 + 12 * Math.sqrt(Math.max(0, ev.S[i] / maxS)));
  const labelPad = 22;
  const half = Math.min(W, H) / 2 - pad;
  let extent = Math.max(4, ...pts.map(([a, b]) => Math.hypot(a, b))) * 1.15;
  let k = half / extent;
  for (let i = 0; i < 2; i++) {
    extent = Math.max(4, ...pts.map(([a, b], j) => Math.hypot(a, b) + (spotR[j] + labelPad) / k)) * 1.08;
    k = half / extent;
  }
  const X = (a) => W / 2 + a * k;
  const Y = (b) => H / 2 - b * k;

  const root = s('svg', { class: 'ring-view eye', viewBox: `0 0 ${W} ${H}`, role: 'img' });
  const step = [1, 2, 5, 10, 15, 20, 30, 45, 60, 90].find((st) => extent / st <= 4) || 90;
  for (let r = step; r <= extent + 1e-9; r += step) {
    root.append(s('circle', { cx: X(0), cy: Y(0), r: r * k, class: 'deg-ring' }));
    root.append(s('text', { x: X(0) + r * k + 3, y: Y(0) - 4, class: 'view-label' }, `${r}°`));
  }
  root.append(s('line', { x1: X(-extent), x2: X(extent), y1: Y(0), y2: Y(0), class: 'axis' }));
  root.append(s('line', { x1: X(0), x2: X(0), y1: Y(-extent), y2: Y(extent), class: 'axis' }));
  if (p.detHalfDeg <= extent) {
    root.append(s('circle', { cx: X(0), cy: Y(0), r: p.detHalfDeg * k, class: 'fov' }));
  }

  let wx = 0; let wy = 0; let ws = 0;
  pts.forEach(([a, b], i) => {
    const frac = ev.S[i] / maxS;
    root.append(s('circle', {
      cx: X(a), cy: Y(b), r: spotR[i].toFixed(1),
      class: 'led-spot', style: `fill:${ledColor(i)}`,
    }));
    root.append(s('text', { x: X(a), y: Y(b) - spotR[i] - 4, 'text-anchor': 'middle', class: 'view-label' }, ev.leds[i].ref));
    wx += ev.S[i] * a; wy += ev.S[i] * b; ws += ev.S[i];
  });
  if (ws > 0) {
    root.append(s('circle', { cx: X(wx / ws), cy: Y(wy / ws), r: 5, class: 'centroid' }));
  }
  const ringDeg = Math.atan2(p.ringRadiusMm, Math.max(p.distanceMm, 1e-6)) / DEG;
  root.append(s('text', { x: 8, y: 16, class: 'view-label strong' }, 'Detector view'));
  root.append(s('text', { x: 8, y: 30, class: 'view-label' }, `ring at ${ringDeg < 10 ? ringDeg.toFixed(1) : Math.round(ringDeg)}° off axis`));
  return root;
}

const fmtD = (d) => `D = ${d < 100 ? d.toFixed(1) : Math.round(d)} mm`;

function markers(sweep, p) {
  const vlines = [{ x: p.distanceMm, cls: 'm-current', label: 'now' }];
  if (sweep.best) vlines.push({ x: sweep.best.d, cls: 'm-best', label: 'sweet spot' });
  const bands = sweep.validRanges.map(([x0, x1]) => ({ x0, x1, cls: 'b-valid' }));
  return { vlines, bands };
}

/** Per-LED amplitude vs distance at the current pose. */
export function signalChart(host, sweep, p, leds) {
  const { vlines, bands } = markers(sweep, p);
  lineChart(host, {
    height: 240,
    logX: true,
    logY: true,
    xLabel: 'distance D (mm)',
    yLabel: 'Amplitude',
    fmtX: fmtD,
    series: leds.map((led, i) => ({
      name: led.ref, cls: `s-led${i + 1}`, decimals: 0,
      points: sweep.rows.map((r) => ({ x: r.d, v: r.S[i] })),
    })),
    hlines: [
      { v: p.satCounts, cls: 'r-sat', label: 'saturation' },
      { v: p.minSnr * p.noiseFloor, cls: 'r-floor', label: `${p.minSnr}× floor` },
    ],
    vlines,
    bands,
  });
}

/** Cramér-Rao resolution (1 sigma) per axis vs distance. */
export function resolutionChart(host, sweep, p) {
  const { vlines, bands } = markers(sweep, p);
  lineChart(host, {
    height: 240,
    logX: true,
    logY: true,
    xLabel: 'distance D (mm)',
    yLabel: '1σ resolution (mm or deg)',
    fmtX: fmtD,
    series: AXES.map((a) => ({
      name: a, cls: `s-${a}`, unit: AXIS_UNITS[a],
      points: sweep.rows.map((r) => ({ x: r.d, v: Number.isFinite(r.crb[a]) ? r.crb[a] : null })),
    })),
    vlines,
    bands,
  });
}
