/* Patient 2-D feedback: fixed home target, moving position dot.
 * Consumes only the latest WebSocket sample; superseded samples are
 * discarded and rendering happens on requestAnimationFrame (spec §20.3).
 * When tracking is lost or data is stale the dot is hidden and a neutral
 * state is shown — stale movement is never displayed as live. */

const canvas = document.getElementById("canvas");
const ctx = canvas.getContext("2d");
const stateDot = document.getElementById("stateDot");

let cfg = {
  mm_to_screen_scale: 20.0,
  max_display_mm: 5.0,
};
let staleAfterMs = 500;

let latest = null;          // newest packet (superseded ones are overwritten)
let latestReceivedAt = 0;   // performance.now() at receipt

apiGet("/api/config")
  .then((c) => {
    cfg = c.feedback;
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

function resize() {
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(window.innerWidth * dpr);
  canvas.height = Math.round(window.innerHeight * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}
window.addEventListener("resize", resize);
resize();

function draw() {
  requestAnimationFrame(draw);
  const w = window.innerWidth;
  const h = window.innerHeight;
  const cx = w / 2;
  const cy = h / 2;
  ctx.clearRect(0, 0, w, h);

  const scale = cfg.mm_to_screen_scale;
  const boundaryR = cfg.max_display_mm * scale;

  // Boundary circle.
  ctx.beginPath();
  ctx.arc(cx, cy, boundaryR, 0, Math.PI * 2);
  ctx.strokeStyle = "#232a35";
  ctx.lineWidth = 2;
  ctx.stroke();

  // Home target (fixed cross).
  ctx.strokeStyle = "#5a86b8";
  ctx.lineWidth = 3;
  const arm = 18;
  ctx.beginPath();
  ctx.moveTo(cx - arm, cy); ctx.lineTo(cx + arm, cy);
  ctx.moveTo(cx, cy - arm); ctx.lineTo(cx, cy + arm);
  ctx.stroke();

  const now = performance.now();
  const stale = latest === null || now - latestReceivedAt > staleAfterMs;
  const p = latest;
  const live =
    !stale &&
    p.patient_feedback &&
    (p.tracking_state === "TRACKING_GOOD" || p.tracking_state === "TRACKING_DEGRADED");

  // Provider-visible state indicator (small, non-textual).
  stateDot.className = "state-dot";
  if (stale || !p) {
    // neutral
  } else if (p.tracking_state === "TRACKING_GOOD") {
    stateDot.classList.add("good");
  } else if (p.tracking_state === "TRACKING_DEGRADED") {
    stateDot.classList.add("degraded");
  } else if (p.tracking_state === "LOST") {
    stateDot.classList.add("lost");
  }

  if (!live) return; // freeze/hide the dot rather than showing stale motion

  // Clamp displayed displacement to the boundary.
  let x = p.patient_feedback.x_mm;
  let y = p.patient_feedback.y_mm;
  const r = Math.hypot(x, y);
  if (r > cfg.max_display_mm) {
    x = (x / r) * cfg.max_display_mm;
    y = (y / r) * cfg.max_display_mm;
  }

  // +y feedback (superior) moves the dot up on screen.
  const dotX = cx + x * scale;
  const dotY = cy - y * scale;

  const good = p.tracking_state === "TRACKING_GOOD";
  ctx.beginPath();
  ctx.arc(dotX, dotY, 14, 0, Math.PI * 2);
  ctx.fillStyle = good ? "#3ecf6f" : "#f0b429";
  ctx.fill();
}

requestAnimationFrame(draw);
