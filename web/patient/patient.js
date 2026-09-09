/* Patient 2-D feedback: fixed home target, moving position dot.
 * Consumes only the latest WebSocket sample; superseded samples are
 * discarded and rendering happens on requestAnimationFrame (spec §20.3).
 * When tracking is lost or not yet started the dot is hidden and a soft
 * waiting cue is shown — stale movement is never displayed as live.
 *
 * Display scale fits the outer boundary to the shorter viewport side
 * (responsive across phones / tablets / kiosks), capped by mm_to_screen_scale
 * on large monitors. Dot, trail, and rings all share one normalized tanh
 * scale (displayMapMm), so ring labels are truthful: N mm of motion lands
 * on the "N mm" ring. Trail samples are stored in raw feedback mm and
 * remapped each frame; chrome/label size tracks the fitted field radius. */

const canvas = document.getElementById("canvas");
const ctx = canvas.getContext("2d");
const waitHint = document.getElementById("waitHint");

let cfg = {
  mm_to_screen_scale: 18.0, // preferred px/mm when the viewport is large enough
  max_display_mm: 15.0,
  boundary_mm: 50.0,
  response_mm: 5.0,
};
// IMU mode: rotation-only feedback in degrees (imu.feedback config section).
let imuCfg = {
  deg_to_screen_scale: 60.0,
  max_display_deg: 5.0,
  boundary_deg: 20.0,
  response_deg: 2.0,
};
let trackingMode = "fiducial"; // from the latest packet's tracking_mode
let staleAfterMs = 500;
let patientTrailEnabled = false;
let patientRingLabels = false;
let patientTimeseriesEnabled = false;
const TRAIL_MS = 1000;
/** Trail in raw feedback mm; mapped + projected each frame. */
/** @type {{t:number,x:number,y:number}[]} */
let trail = [];

/** 60 s scanning oscilloscope of distance-from-center (feedback units). */
const TS_WINDOW_MS = 60000;
const TS_MAX_SAMPLES = 3600; // ~60 Hz cap
/** @type {{t:number,r:number}[]} */
const tsBuf = [];
const tsStrip = document.getElementById("tsStrip");
const tsCanvas = document.getElementById("tsCanvas");
const tsCtx = tsCanvas ? tsCanvas.getContext("2d") : null;

let latest = null;          // newest packet (superseded ones are overwritten)
let latestReceivedAt = 0;   // performance.now() at receipt

apiGet("/api/config")
  .then((c) => {
    cfg = { ...cfg, ...c.feedback };
    if (c.imu && c.imu.feedback) imuCfg = { ...imuCfg, ...c.imu.feedback };
    staleAfterMs = c.web.stale_after_ms;
  })
  .catch(() => {});

async function refreshPatientPrefs() {
  try {
    const [o, c] = await Promise.all([apiGet("/api/overlay"), apiGet("/api/config")]);
    patientTrailEnabled = !!(o.patient && o.patient.trail);
    patientRingLabels = !!(o.patient && o.patient.ring_labels);
    const wantTs = !!(o.patient && o.patient.timeseries);
    if (wantTs !== patientTimeseriesEnabled) {
      patientTimeseriesEnabled = wantTs;
      if (!wantTs) tsBuf.length = 0;
      syncTimeseriesStrip();
    } else {
      patientTimeseriesEnabled = wantTs;
    }
    if (!patientTrailEnabled) trail.length = 0;
    if (c.feedback) cfg = { ...cfg, ...c.feedback };
    if (c.imu && c.imu.feedback) imuCfg = { ...imuCfg, ...c.imu.feedback };
    if (c.web && c.web.stale_after_ms != null) staleAfterMs = c.web.stale_after_ms;
  } catch (_) { /* keep last known */ }
}
refreshPatientPrefs();
setInterval(refreshPatientPrefs, 1000);

loadAppCredit();

connectTrackingWS(
  (p) => {
    latest = p;
    latestReceivedAt = performance.now();
    if (p.tracking_mode && p.tracking_mode !== trackingMode) {
      trackingMode = p.tracking_mode;
      trail.length = 0; // units changed (mm <-> deg): drop stale samples
      tsBuf.length = 0;
    }
  },
  (status) => {
    if (status === "disconnected") latest = null;
  }
);

/** CSS-pixel viewport size (visualViewport when available — mobile chrome). */
function viewportSize() {
  const vv = window.visualViewport;
  if (vv && vv.width > 0 && vv.height > 0) {
    return { w: vv.width, h: vv.height };
  }
  return { w: window.innerWidth, h: window.innerHeight };
}

/**
 * Right keepout for TFT/Chromium clip (CSS px). Canvas stays full-bleed;
 * targeting UI is laid out in the remaining width so nothing sits in the crop.
 */
const SAFE_RIGHT_PX = 20;

function contentSize() {
  const { w, h } = viewportSize();
  return { fullW: w, h, w: Math.max(1, w - SAFE_RIGHT_PX) };
}

function resize() {
  const dpr = window.devicePixelRatio || 1;
  const { w, h } = viewportSize();
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  canvas.style.width = `${w}px`;
  canvas.style.height = `${h}px`;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}
window.addEventListener("resize", resize);
window.visualViewport?.addEventListener("resize", resize);
window.visualViewport?.addEventListener("scroll", resize);
resize();

/** Soft radii used by the display mapping — mm (fiducial) or deg (IMU). */
function displayLimits() {
  if (trackingMode === "imu") {
    const guide = Math.max(imuCfg.max_display_deg || 5, 1e-3);
    const boundary = Math.max(
      imuCfg.boundary_deg != null ? imuCfg.boundary_deg : guide * 1.6, guide
    );
    const response = Math.max(
      imuCfg.response_deg != null ? imuCfg.response_deg : guide * 0.35, 1e-3
    );
    return { guide, boundary, response };
  }
  const guide = Math.max(cfg.max_display_mm || 15, 1e-3);
  const boundary = Math.max(cfg.boundary_mm != null ? cfg.boundary_mm : guide * 1.6, guide);
  const response = Math.max(cfg.response_mm != null ? cfg.response_mm : guide * 0.35, 1e-3);
  return { guide, boundary, response };
}

/** Unit suffix for ring labels ("mm" of motion or "°" of head rotation). */
function displayUnit() {
  return trackingMode === "imu" ? "°" : " mm";
}

/**
 * px per unit (mm or deg) for the current viewport. Outer boundary always
 * fits the shorter side (100% responsive field); never exceeds the preferred
 * scale on large displays so motion gain stays predictable on big monitors.
 */
function screenScale(w, h) {
  const { boundary } = displayLimits();
  const pad = 0.88; // use most of the shorter side, leave a thin margin
  const fit = (Math.min(w, h) * pad) / (2 * boundary);
  const preferredCfg =
    trackingMode === "imu" ? imuCfg.deg_to_screen_scale : cfg.mm_to_screen_scale;
  const preferred = Math.max(preferredCfg || fit, 1e-3);
  return Math.min(preferred, fit);
}

/** Nice mm step (1/2/2.5/5 × 10^k) giving ~4–6 rings at any boundary size. */
function ringIntervalMm(boundaryMm) {
  const raw = Math.max(boundaryMm, 1e-3) / 5;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  for (const m of [1, 2, 2.5, 5]) {
    if (m * mag >= raw * 0.85) return m * mag;
  }
  return 10 * mag;
}

/**
 * Normalized tanh display scale (mm of motion → mm on the display grid).
 * Extra gain near the origin (c/tanh(c)), soft compression approaching the
 * boundary, and motion of exactly boundary mm lands on the boundary ring.
 * Curvature c = boundary/response is bounded so a large boundary never pins
 * mid-range motion to the rim (the old boundary*tanh(r/response) saturated
 * within a few × response_mm regardless of boundary size).
 */
function displayMapMm(rMm) {
  const { boundary, response } = displayLimits();
  const c = boundary / Math.max(response, boundary * 0.45);
  return (boundary * Math.tanh((c * rMm) / boundary)) / Math.tanh(c);
}

/** Maps a raw feedback offset onto the display; t is 0..1 rim progress. */
function mapDisplacement(xMm, yMm) {
  const { boundary } = displayLimits();
  const r = Math.hypot(xMm, yMm);
  if (r < 1e-9) return { x: 0, y: 0, t: 0 };
  const mapped = Math.min(displayMapMm(r), boundary);
  const s = mapped / r;
  return { x: xMm * s, y: yMm * s, t: Math.min(mapped / boundary, 1) };
}

function syncTimeseriesStrip() {
  if (!tsStrip) return;
  tsStrip.classList.toggle("hidden", !patientTimeseriesEnabled);
  document.body.classList.toggle("ts-on", patientTimeseriesEnabled);
  tsStrip.setAttribute("aria-hidden", patientTimeseriesEnabled ? "false" : "true");
}

function pushTimeseriesSample(now, r) {
  if (!patientTimeseriesEnabled) return;
  const last = tsBuf[tsBuf.length - 1];
  // Keep the ring dense but skip near-duplicates at high packet rates.
  if (last && now - last.t < 16 && Math.abs(r - last.r) < 1e-4) {
    last.t = now;
    last.r = r;
  } else {
    tsBuf.push({ t: now, r });
  }
  const cutoff = now - TS_WINDOW_MS;
  while (tsBuf.length && tsBuf[0].t < cutoff) tsBuf.shift();
  while (tsBuf.length > TS_MAX_SAMPLES) tsBuf.shift();
}

/** Size the footer plot canvas (CSS px × dpr). */
function sizeTimeseriesCanvas() {
  if (!tsCanvas || !tsStrip) return null;
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.min(window.innerWidth - 24 - SAFE_RIGHT_PX, 1920));
  const h = 68;
  const bw = Math.round(w * dpr);
  const bh = Math.round(h * dpr);
  if (tsCanvas.width !== bw || tsCanvas.height !== bh) {
    tsCanvas.width = bw;
    tsCanvas.height = bh;
  }
  tsCanvas.style.width = `${w}px`;
  tsCanvas.style.height = `${h}px`;
  return { dpr, w, h };
}

/** Scanning oscilloscope: write head wraps every 60 s; y is fixed to boundary. */
function drawTimeseries(now) {
  if (!patientTimeseriesEnabled || !tsCanvas || !tsCtx || !tsStrip) return;
  const sized = sizeTimeseriesCanvas();
  if (!sized) return;
  const { dpr, w, h } = sized;
  tsCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
  tsCtx.clearRect(0, 0, w, h);

  const padL = 36;
  const padR = 8;
  const padT = 6;
  const padB = 6;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const { boundary } = displayLimits();
  const yMax = Math.max(boundary, 1e-3);

  const xForPhase = (phase01) => padL + phase01 * plotW;
  const yFor = (r) => padT + plotH - (Math.min(Math.max(r, 0), yMax) / yMax) * plotH;
  const phaseOf = (t) => {
    const m = ((t % TS_WINDOW_MS) + TS_WINDOW_MS) % TS_WINDOW_MS;
    return m / TS_WINDOW_MS;
  };
  const writePhase = phaseOf(now);
  const writeX = xForPhase(writePhase);

  // Grid + fixed y labels.
  tsCtx.strokeStyle = "rgba(220, 227, 238, 0.10)";
  tsCtx.lineWidth = 1;
  tsCtx.beginPath();
  for (const f of [0, 0.5, 1]) {
    const y = padT + plotH * (1 - f);
    tsCtx.moveTo(padL, y);
    tsCtx.lineTo(padL + plotW, y);
  }
  for (let s = 0; s <= 6; s++) {
    const x = xForPhase(s / 6);
    tsCtx.moveTo(x, padT);
    tsCtx.lineTo(x, padT + plotH);
  }
  tsCtx.stroke();

  tsCtx.fillStyle = "rgba(220, 227, 238, 0.45)";
  tsCtx.font = "10px system-ui, -apple-system, sans-serif";
  tsCtx.textAlign = "right";
  tsCtx.textBaseline = "middle";
  const unit = displayUnit().trim();
  const topLabel = Number.isInteger(yMax) ? String(yMax) : yMax.toFixed(1);
  tsCtx.fillText(topLabel, padL - 4, yFor(yMax));
  tsCtx.fillText("0", padL - 4, yFor(0));
  tsCtx.textAlign = "left";
  tsCtx.fillStyle = "rgba(220, 227, 238, 0.32)";
  tsCtx.fillText(unit, padL + 4, padT + 8);

  // Trace: draw segments that do not cross the wrap/erase gap.
  const erasePad = 0.012; // blank ahead of the write head
  tsCtx.strokeStyle = "rgba(69, 232, 135, 0.9)";
  tsCtx.lineWidth = 1.5;
  tsCtx.lineJoin = "round";
  tsCtx.beginPath();
  let pen = false;
  let prevPhase = null;
  for (const s of tsBuf) {
    if (now - s.t > TS_WINDOW_MS) {
      pen = false;
      continue;
    }
    const ph = phaseOf(s.t);
    // Skip the erase band just ahead of the scanning beam.
    const ahead = (ph - writePhase + 1) % 1;
    if (ahead > 0 && ahead < erasePad) {
      pen = false;
      prevPhase = ph;
      continue;
    }
    // Break the stroke at wrap or large phase jumps.
    if (prevPhase != null && (ph < prevPhase - 0.5 || Math.abs(ph - prevPhase) > 0.05)) {
      pen = false;
    }
    const px = xForPhase(ph);
    const py = yFor(s.r);
    if (pen) tsCtx.lineTo(px, py);
    else tsCtx.moveTo(px, py);
    pen = true;
    prevPhase = ph;
  }
  tsCtx.stroke();

  // Scanning beam.
  tsCtx.strokeStyle = "rgba(220, 227, 238, 0.55)";
  tsCtx.lineWidth = 1;
  tsCtx.beginPath();
  tsCtx.moveTo(writeX, padT);
  tsCtx.lineTo(writeX, padT + plotH);
  tsCtx.stroke();
}

function lerp(a, b, t) {
  return a + (b - a) * t;
}

function mixRgb(a, b, t) {
  return [
    Math.round(lerp(a[0], b[0], t)),
    Math.round(lerp(a[1], b[1], t)),
    Math.round(lerp(a[2], b[2], t)),
  ];
}

function rgba(rgb, a) {
  return `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${a})`;
}

function drawSensitivityField(cx, cy, scale, waiting, ui, guideMm, boundaryMm, showLabels) {
  const guideR = displayMapMm(guideMm) * scale;
  const boundaryR = boundaryMm * scale;
  // Soft radial wash: denser feel near center (higher sensitivity zone).
  const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, boundaryR);
  const base = waiting ? 0.07 : 0.12;
  const guideT = Math.min(guideR / Math.max(boundaryR, 1e-6), 0.98);
  g.addColorStop(0, `rgba(120, 170, 230, ${base + 0.10})`);
  g.addColorStop(guideT * 0.55, `rgba(110, 160, 220, ${base * 0.65})`);
  g.addColorStop(guideT, `rgba(100, 150, 210, ${base * 0.35})`);
  g.addColorStop(1, "rgba(90, 134, 184, 0)");
  ctx.beginPath();
  ctx.arc(cx, cy, boundaryR, 0, Math.PI * 2);
  ctx.fillStyle = g;
  ctx.fill();

  const labelAngle = -Math.PI / 4; // upper-right
  // Label size tracks fitted field radius (≈ viewport), not guide mm.
  const fontPx = Math.max(10, Math.round(12 * ui));

  function formatMm(mm) {
    const v = Math.round(mm * 10) / 10;
    return `${Number.isInteger(v) ? v.toFixed(0) : v.toFixed(1)}${displayUnit()}`;
  }

  function labelAt(radius, text, alpha) {
    if (!showLabels) return;
    const lx = cx + Math.cos(labelAngle) * radius;
    const ly = cy + Math.sin(labelAngle) * radius;
    ctx.font = `${fontPx}px system-ui, -apple-system, sans-serif`;
    ctx.textAlign = "left";
    ctx.textBaseline = "bottom";
    ctx.fillStyle = `rgba(170, 200, 235, ${alpha})`;
    ctx.fillText(text, lx + 4 * ui, ly - 2 * ui);
  }

  // Concentric rings at stable mm steps, positioned on the tanh display
  // scale — each ring sits exactly where that much head motion puts the dot.
  const step = ringIntervalMm(boundaryMm);
  const minLabelGap = 16 * ui;
  let lastLabelR = 0;
  let guideOnStep = false;
  for (let mm = step; mm < boundaryMm - step * 0.05; mm += step) {
    const r = displayMapMm(mm) * scale;
    const onGuide = Math.abs(mm - guideMm) <= step * 0.2;
    if (onGuide) guideOnStep = true;
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.strokeStyle = onGuide
      ? (waiting ? "rgba(120, 155, 195, 0.85)" : "#6a8fbc")
      : `rgba(140, 185, 240, ${0.22 + 0.14 * (1 - mm / boundaryMm)})`;
    ctx.lineWidth = (onGuide ? 2.25 : 1.25) * ui;
    ctx.stroke();
    // Declutter: tanh compression bunches outer rings; skip labels that
    // would crowd the previous one or the boundary label.
    if (r - lastLabelR >= minLabelGap && boundaryR - r >= minLabelGap) {
      labelAt(r, formatMm(mm), onGuide ? 0.7 : 0.42 + 0.2 * (mm / boundaryMm));
      lastLabelR = r;
    }
  }

  // Emphasize the guide circle if it didn't land on a step ring.
  if (!guideOnStep) {
    ctx.beginPath();
    ctx.arc(cx, cy, guideR, 0, Math.PI * 2);
    ctx.strokeStyle = waiting ? "rgba(120, 155, 195, 0.85)" : "#6a8fbc";
    ctx.lineWidth = 2.25 * ui;
    ctx.stroke();
    labelAt(guideR, formatMm(guideMm), 0.7);
  }

  // Soft outer boundary (absolute max) — may clip when larger than the viewport.
  ctx.beginPath();
  ctx.arc(cx, cy, boundaryR, 0, Math.PI * 2);
  ctx.strokeStyle = "rgba(120, 155, 195, 0.55)";
  ctx.lineWidth = 1.5 * ui;
  ctx.setLineDash([6 * ui, 8 * ui]);
  ctx.stroke();
  ctx.setLineDash([]);
  labelAt(boundaryR, formatMm(boundaryMm), 0.55);
}

function drawHome(cx, cy, pulse, ui) {
  const arm = (18 + pulse * 2) * ui;
  ctx.strokeStyle = `rgba(160, 205, 255, ${0.88 + pulse * 0.12})`;
  ctx.lineWidth = 3.25 * ui;
  ctx.beginPath();
  ctx.moveTo(cx - arm, cy); ctx.lineTo(cx + arm, cy);
  ctx.moveTo(cx, cy - arm); ctx.lineTo(cx, cy + arm);
  ctx.stroke();
}

/** Approximate MATLAB jet (old→new) as RGB. */
const JET_STOPS = [
  [0.00, [0, 0, 128]],
  [0.20, [0, 0, 255]],
  [0.40, [0, 255, 255]],
  [0.60, [0, 255, 0]],
  [0.80, [255, 255, 0]],
  [1.00, [255, 0, 0]],
];

function jetRgb(t) {
  t = Math.max(0, Math.min(1, t));
  for (let i = 0; i < JET_STOPS.length - 1; i++) {
    const [t0, c0] = JET_STOPS[i];
    const [t1, c1] = JET_STOPS[i + 1];
    if (t <= t1 || i === JET_STOPS.length - 2) {
      const u = t1 <= t0 ? 0 : (t - t0) / (t1 - t0);
      return mixRgb(c0, c1, Math.max(0, Math.min(1, u)));
    }
  }
  return JET_STOPS[JET_STOPS.length - 1][1];
}

/** Chaikin corner-cutting; keeps timestamps in sync with positions. */
function chaikinSmooth(samples, iterations = 2) {
  let pts = samples.map((s) => ({ t: s.t, x: s.x, y: s.y }));
  for (let n = 0; n < iterations; n++) {
    if (pts.length < 2) break;
    const next = [pts[0]];
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i];
      const b = pts[i + 1];
      next.push({
        t: 0.75 * a.t + 0.25 * b.t,
        x: 0.75 * a.x + 0.25 * b.x,
        y: 0.75 * a.y + 0.25 * b.y,
      });
      next.push({
        t: 0.25 * a.t + 0.75 * b.t,
        x: 0.25 * a.x + 0.75 * b.x,
        y: 0.25 * a.y + 0.75 * b.y,
      });
    }
    next.push(pts[pts.length - 1]);
    pts = next;
  }
  return pts;
}

/** Subtle ~1 s smoothed path; color encodes age (jet: old blue → new red). */
function drawTrail(cx, cy, scale, ui) {
  const now = performance.now();
  while (trail.length && now - trail[0].t > TRAIL_MS) trail.shift();
  if (trail.length < 2) return;
  // Map raw mm → display mm with current boundary/response, then to pixels.
  const mappedSamples = trail.map((s) => {
    const m = mapDisplacement(s.x, s.y);
    return { t: s.t, x: m.x, y: m.y };
  });
  const smooth = chaikinSmooth(mappedSamples, 2);
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  for (let i = 1; i < smooth.length; i++) {
    const a = smooth[i - 1];
    const b = smooth[i];
    const freshness = Math.max(0, Math.min(1, 1 - (now - b.t) / TRAIL_MS));
    const alpha = 0.12 + 0.48 * freshness;
    const ax = cx + a.x * scale;
    const ay = cy - a.y * scale;
    const bx = cx + b.x * scale;
    const by = cy - b.y * scale;
    ctx.beginPath();
    ctx.moveTo(ax, ay);
    ctx.lineTo(bx, by);
    ctx.strokeStyle = rgba(jetRgb(freshness), alpha);
    ctx.lineWidth = Math.max(1.5, 2.5 * ui);
    ctx.stroke();
  }
}

function draw() {
  requestAnimationFrame(draw);
  const { w, h, fullW } = contentSize();
  const cx = w / 2;
  const cy = h / 2;
  ctx.clearRect(0, 0, fullW, h);

  const scale = screenScale(w, h);
  const { guide, boundary } = displayLimits();
  const boundaryR = boundary * scale;
  // Chrome tracks the fitted outer field (viewport-relative), not guide mm,
  // so raising Boundary keeps labels/strokes a consistent on-screen size.
  const ui = Math.max(0.55, Math.min(1.35, boundaryR / 350));

  const now = performance.now();
  const stale = latest === null || now - latestReceivedAt > staleAfterMs;
  const p = latest;
  const live =
    !stale &&
    p.patient_feedback &&
    (p.tracking_state === "TRACKING_GOOD" || p.tracking_state === "TRACKING_DEGRADED");
  const waiting = !live;

  drawSensitivityField(cx, cy, scale, waiting, ui, guide, boundary, patientRingLabels);

  const awaitingStart =
    !p ||
    p.tracking_state === "IDLE" ||
    p.tracking_state === "SETUP" ||
    p.tracking_state === "READY" ||
    p.tracking_state === "STOPPED";
  if (waitHint) waitHint.classList.toggle("hidden", !awaitingStart);

  if (waiting) {
    trail.length = 0;
    const breath = 0.5 - 0.5 * Math.cos(((now / 1800) % 1) * Math.PI * 2);
    drawHome(cx, cy, breath, ui);
    drawTimeseries(now);
    return;
  }

  drawHome(cx, cy, 0, ui);

  // IMU packets carry degrees (inversion applied server-side); fiducial
  // packets carry mm with client-side inversion preserved.
  let x, y;
  if (trackingMode === "imu") {
    x = p.patient_feedback.x_deg;
    y = p.patient_feedback.y_deg;
  } else {
    x = p.patient_feedback.x_mm;
    y = p.patient_feedback.y_mm;
    if (cfg.invert_x) x = -x;
    if (cfg.invert_y) y = -y;
  }

  const mapped = mapDisplacement(x, y);
  // +y feedback (superior) moves the dot up on screen.
  const dotX = cx + mapped.x * scale;
  const dotY = cy - mapped.y * scale;

  const good = p.tracking_state === "TRACKING_GOOD";
  const core = good ? [55, 230, 120] : [255, 200, 55];
  const edge = good ? [95, 175, 130] : [190, 165, 90];
  // Soften slightly toward the outer boundary; keep the core vivid.
  const t = mapped.t * mapped.t;
  const rgb = mixRgb(core, edge, t * 0.75);
  const alpha = lerp(1.0, 0.72, t);

  if (patientTrailEnabled) {
    const last = trail[trail.length - 1];
    // Store raw feedback mm; remap + project every frame with current scale/boundary.
    if (!last || Math.hypot(x - last.x, y - last.y) > 0.05) {
      trail.push({ t: now, x, y });
    } else {
      last.t = now;
    }
    drawTrail(cx, cy, scale, ui);
  }

  pushTimeseriesSample(now, Math.hypot(x, y));

  ctx.beginPath();
  ctx.arc(dotX, dotY, 14 * ui, 0, Math.PI * 2);
  ctx.fillStyle = rgba(rgb, alpha);
  ctx.fill();

  // Soft halo that fades with eccentricity.
  ctx.beginPath();
  ctx.arc(dotX, dotY, 24 * ui, 0, Math.PI * 2);
  ctx.fillStyle = rgba(rgb, 0.28 * (1 - t * 0.7));
  ctx.fill();

  drawTimeseries(now);
}

syncTimeseriesStrip();
requestAnimationFrame(draw);
