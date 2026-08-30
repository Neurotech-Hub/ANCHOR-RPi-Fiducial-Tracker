/* Patient 2-D feedback: fixed home target, moving position dot.
 * Consumes only the latest WebSocket sample; superseded samples are
 * discarded and rendering happens on requestAnimationFrame (spec §20.3).
 * When tracking is lost or not yet started the dot is hidden and a soft
 * waiting cue is shown — stale movement is never displayed as live.
 *
 * Display scale is viewport-relative: the outer boundary always fits the
 * shorter screen side so phones, tablets, and kiosk monitors all work. */

const canvas = document.getElementById("canvas");
const ctx = canvas.getContext("2d");
const stateDot = document.getElementById("stateDot");

let cfg = {
  mm_to_screen_scale: 18.0, // preferred px/mm when the viewport is large enough
  max_display_mm: 15.0,
  boundary_mm: 24.0,
  response_mm: 5.0,
};
let staleAfterMs = 500;

let latest = null;          // newest packet (superseded ones are overwritten)
let latestReceivedAt = 0;   // performance.now() at receipt

apiGet("/api/config")
  .then((c) => {
    cfg = { ...cfg, ...c.feedback };
    staleAfterMs = c.web.stale_after_ms;
  })
  .catch(() => {});

connectTrackingWS(
  (p) => {
    latest = p;
    latestReceivedAt = performance.now();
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

/** Soft radii (mm) used by the display mapping. */
function displayLimits() {
  const guide = Math.max(cfg.max_display_mm || 15, 1e-3);
  const boundary = Math.max(cfg.boundary_mm != null ? cfg.boundary_mm : guide * 1.6, guide);
  const response = Math.max(cfg.response_mm != null ? cfg.response_mm : guide * 0.35, 1e-3);
  return { guide, boundary, response };
}

/**
 * px per mm for the current viewport. Shrinks below the configured preference
 * whenever the outer boundary would otherwise clip; never exceeds the preferred
 * scale on large displays (keeps motion gain predictable on big monitors).
 */
function screenScale(w, h) {
  const { boundary } = displayLimits();
  const pad = 0.88; // use most of the shorter side, leave a thin margin
  const fit = (Math.min(w, h) * pad) / (2 * boundary);
  const preferred = Math.max(cfg.mm_to_screen_scale || fit, 1e-3);
  return Math.min(preferred, fit);
}

/**
 * Center-weighted mapping: high gain near the origin, soft compression outward.
 * Returns mapped mm offsets and a 0..1 progress toward the outer boundary
 * (used for desaturation).
 */
function mapDisplacement(xMm, yMm) {
  const { boundary, response } = displayLimits();
  const r = Math.hypot(xMm, yMm);
  if (r < 1e-9) return { x: 0, y: 0, t: 0 };
  const mapped = boundary * Math.tanh(r / response);
  const s = mapped / r;
  return { x: xMm * s, y: yMm * s, t: Math.min(mapped / boundary, 1) };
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

function drawSensitivityField(cx, cy, guideR, boundaryR, waiting, ui) {
  // Soft radial wash: denser feel near center (higher sensitivity zone).
  const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, boundaryR);
  const base = waiting ? 0.07 : 0.12;
  g.addColorStop(0, `rgba(120, 170, 230, ${base + 0.10})`);
  g.addColorStop(guideR / boundaryR * 0.55, `rgba(110, 160, 220, ${base * 0.65})`);
  g.addColorStop(guideR / boundaryR, `rgba(100, 150, 210, ${base * 0.35})`);
  g.addColorStop(1, "rgba(90, 134, 184, 0)");
  ctx.beginPath();
  ctx.arc(cx, cy, boundaryR, 0, Math.PI * 2);
  ctx.fillStyle = g;
  ctx.fill();

  // Concentric rings — closer spacing near center suggests higher gain.
  const rings = [0.2, 0.4, 0.65, 1.0];
  for (const f of rings) {
    ctx.beginPath();
    ctx.arc(cx, cy, guideR * f, 0, Math.PI * 2);
    ctx.strokeStyle = `rgba(140, 185, 240, ${0.32 * (1.15 - f)})`;
    ctx.lineWidth = 1.25 * ui;
    ctx.stroke();
  }

  // Guide circle (primary).
  ctx.beginPath();
  ctx.arc(cx, cy, guideR, 0, Math.PI * 2);
  ctx.strokeStyle = waiting ? "rgba(120, 155, 195, 0.85)" : "#6a8fbc";
  ctx.lineWidth = 2.25 * ui;
  ctx.stroke();

  // Soft outer boundary (absolute max).
  ctx.beginPath();
  ctx.arc(cx, cy, boundaryR, 0, Math.PI * 2);
  ctx.strokeStyle = "rgba(120, 155, 195, 0.55)";
  ctx.lineWidth = 1.5 * ui;
  ctx.setLineDash([6 * ui, 8 * ui]);
  ctx.stroke();
  ctx.setLineDash([]);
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

function draw() {
  requestAnimationFrame(draw);
  const { w, h } = viewportSize();
  const cx = w / 2;
  const cy = h / 2;
  ctx.clearRect(0, 0, w, h);

  const scale = screenScale(w, h);
  const { guide, boundary } = displayLimits();
  const guideR = guide * scale;
  const boundaryR = boundary * scale;
  // Chrome (crosshair, stroke, dot) tracks the fitted field size.
  const ui = Math.max(0.55, Math.min(1.35, guideR / 200));

  const now = performance.now();
  const stale = latest === null || now - latestReceivedAt > staleAfterMs;
  const p = latest;
  const live =
    !stale &&
    p.patient_feedback &&
    (p.tracking_state === "TRACKING_GOOD" || p.tracking_state === "TRACKING_DEGRADED");
  const waiting = !live;

  drawSensitivityField(cx, cy, guideR, boundaryR, waiting, ui);

  // Provider-visible state indicator (small, non-textual).
  stateDot.className = "state-dot";
  if (stale || !p) {
    stateDot.classList.add("idle");
  } else if (p.tracking_state === "TRACKING_GOOD") {
    stateDot.classList.add("good");
  } else if (p.tracking_state === "TRACKING_DEGRADED") {
    stateDot.classList.add("degraded");
  } else if (p.tracking_state === "LOST") {
    stateDot.classList.add("lost");
  } else {
    stateDot.classList.add("idle");
  }

  if (waiting) {
    const breath = 0.5 - 0.5 * Math.cos(((now / 1800) % 1) * Math.PI * 2);
    drawHome(cx, cy, breath, ui);
    return;
  }

  drawHome(cx, cy, 0, ui);

  let x = p.patient_feedback.x_mm;
  let y = p.patient_feedback.y_mm;
  if (cfg.invert_x) x = -x;
  if (cfg.invert_y) y = -y;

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

  ctx.beginPath();
  ctx.arc(dotX, dotY, 14 * ui, 0, Math.PI * 2);
  ctx.fillStyle = rgba(rgb, alpha);
  ctx.fill();

  // Soft halo that fades with eccentricity.
  ctx.beginPath();
  ctx.arc(dotX, dotY, 24 * ui, 0, Math.PI * 2);
  ctx.fillStyle = rgba(rgb, 0.28 * (1 - t * 0.7));
  ctx.fill();
}

requestAnimationFrame(draw);
