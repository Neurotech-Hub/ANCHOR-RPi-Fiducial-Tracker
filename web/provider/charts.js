/* Rolling 30 s timeseries under the provider video: translations + effective
 * motion (mm) and rotations (deg). Dependency-free canvas rendering; the
 * window scrolls continuously (latest at the right) and line gaps appear
 * whenever no trustworthy pose is being published. */

const CHART_WINDOW_MS = 30000;
const CHART_GRID_MS = 5000;
const CHART_ACTIVE_STATES = new Set(["BASELINING", "TRACKING_GOOD", "TRACKING_DEGRADED", "LOST"]);
const IMU_CHART_STATES = new Set(["READY", "BASELINING", "TRACKING_GOOD", "TRACKING_DEGRADED", "LOST"]);

const chartBuffer = []; // {t, x, y, z, motion, roll, pitch, yaw, effrot, angvel}
let chartFrozenAt = null; // wall time when the session ended; null while live
let chartMode = "fiducial"; // "fiducial" | "imu" — selects panel-1 series/title

const MM_SERIES = [
  { key: "x", label: "X", color: "#ef5350" },
  { key: "y", label: "Y", color: "#3ecf6f" },
  { key: "z", label: "Z", color: "#4da3ff" },
  { key: "motion", label: "Motion", color: "#f0f3f8", width: 2 },
];
const DEG_SERIES = [
  { key: "roll", label: "Roll", color: "#f0b429" },
  { key: "pitch", label: "Pitch", color: "#ab7df6" },
  { key: "yaw", label: "Yaw", color: "#2fd6c3" },
];
// IMU mode replaces the mm panel: combined rotation + angular speed.
const IMU_TOP_SERIES = [
  { key: "effrot", label: "Rotation", color: "#f0f3f8", width: 2 },
  { key: "angvel", label: "Ang vel", color: "#4da3ff" },
];

const CHART_TITLES = {
  fiducial: { top: "Translation / motion (mm) — 30 s", bottom: "Rotation (deg) — 30 s" },
  imu: { top: "Effective rotation (°) / angular velocity (°/s) — 30 s", bottom: "Rotation (deg) — 30 s" },
};

function chartTopSeries() {
  return chartMode === "imu" ? IMU_TOP_SERIES : MM_SERIES;
}

/* Switch chart layout between fiducial (mm panel) and IMU (deg-only). */
function chartsSetMode(mode) {
  if (mode === chartMode) return;
  chartMode = mode;
  chartBuffer.length = 0;
  chartFrozenAt = null;
  const titles = CHART_TITLES[mode] || CHART_TITLES.fiducial;
  const topTitle = document.getElementById("chartMmTitle");
  const bottomTitle = document.getElementById("chartDegTitle");
  if (topTitle) topTitle.textContent = titles.top;
  if (bottomTitle) bottomTitle.textContent = titles.bottom;
  const topLegend = document.getElementById("legendMm");
  if (topLegend) {
    topLegend.innerHTML = "";
    buildLegend(topLegend, chartTopSeries());
  }
}

/* Called from provider.js for every WebSocket packet. Fiducial traces run
 * only during an active session; IMU plots as soon as the device is connected
 * (READY onward) and freeze on disconnect. */
function chartsPush(p) {
  const imuLive = (p.tracking_mode === "imu") && (
    (p.imu && p.imu.connected) || IMU_CHART_STATES.has(p.tracking_state)
  );
  const active = chartMode === "imu" ? imuLive : CHART_ACTIVE_STATES.has(p.tracking_state);
  if (!active) {
    if (chartFrozenAt === null && chartBuffer.length) chartFrozenAt = performance.now();
    return;
  }
  if (chartFrozenAt !== null) {
    chartBuffer.length = 0; // new session / reconnect: start a fresh window
    chartFrozenAt = null;
  }
  const fp = p.filtered_pose;
  chartBuffer.push({
    t: performance.now(),
    x: fp ? fp.x_mm : null,
    y: fp ? fp.y_mm : null,
    z: fp ? fp.z_mm : null,
    motion: p.effective_motion_mm ?? null,
    roll: fp ? fp.roll_deg : null,
    pitch: fp ? fp.pitch_deg : null,
    yaw: fp ? fp.yaw_deg : null,
    effrot: p.effective_rotation_deg ?? null,
    angvel: p.angular_velocity_dps ?? null,
  });
  const cutoff = performance.now() - CHART_WINDOW_MS - 1000;
  while (chartBuffer.length && chartBuffer[0].t < cutoff) chartBuffer.shift();
}

/* Round a positive value up to a 1-2-5 "nice" scale limit. */
function niceCeil(v) {
  const exp = Math.floor(Math.log10(v));
  const base = Math.pow(10, exp);
  const frac = v / base;
  const nice = frac <= 1 ? 1 : frac <= 2 ? 2 : frac <= 5 ? 5 : 10;
  return nice * base;
}

function buildLegend(container, series) {
  for (const s of series) {
    const item = document.createElement("span");
    item.className = "legend-item";
    const swatch = document.createElement("span");
    swatch.className = "legend-swatch";
    swatch.style.background = s.color;
    item.appendChild(swatch);
    item.appendChild(document.createTextNode(s.label));
    container.appendChild(item);
  }
}

function drawPanel(canvas, series, minSpan) {
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  if (w === 0 || h === 0) return;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const padLeft = 38;
  const padRight = 6;
  const padY = 4;
  const plotW = w - padLeft - padRight;
  const plotH = h - 2 * padY;
  const now = chartFrozenAt ?? performance.now();
  const t0 = now - CHART_WINDOW_MS;

  // Symmetric auto-scale from the data in view, with a noise floor.
  let maxAbs = minSpan;
  for (const pt of chartBuffer) {
    for (const s of series) {
      const v = pt[s.key];
      if (v !== null && Math.abs(v) > maxAbs) maxAbs = Math.abs(v);
    }
  }
  const scale = niceCeil(maxAbs);

  const xFor = (t) => padLeft + ((t - t0) / CHART_WINDOW_MS) * plotW;
  const yFor = (v) => padY + plotH / 2 - (v / scale) * (plotH / 2);

  // Grid: vertical lines every 5 s (anchored to "now"), zero + half lines.
  ctx.strokeStyle = "#232a35";
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let k = 0; k <= CHART_WINDOW_MS / CHART_GRID_MS; k++) {
    const x = xFor(now - k * CHART_GRID_MS);
    ctx.moveTo(x, padY);
    ctx.lineTo(x, padY + plotH);
  }
  for (const v of [-0.5, 0.5]) {
    ctx.moveTo(padLeft, yFor(v * scale));
    ctx.lineTo(padLeft + plotW, yFor(v * scale));
  }
  ctx.stroke();

  // Zero axis, slightly stronger.
  ctx.strokeStyle = "#2f3745";
  ctx.beginPath();
  ctx.moveTo(padLeft, yFor(0));
  ctx.lineTo(padLeft + plotW, yFor(0));
  ctx.stroke();

  // Y-axis labels.
  ctx.fillStyle = "#8b95a7";
  ctx.font = "10px system-ui, sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  ctx.fillText(`+${scale}`, padLeft - 4, yFor(scale) + 5);
  ctx.fillText("0", padLeft - 4, yFor(0));
  ctx.fillText(`\u2212${scale}`, padLeft - 4, yFor(-scale) - 5);

  // Series traces with gaps at null samples.
  ctx.save();
  ctx.beginPath();
  ctx.rect(padLeft, padY, plotW, plotH);
  ctx.clip();
  for (const s of series) {
    ctx.strokeStyle = s.color;
    ctx.lineWidth = s.width || 1.25;
    ctx.beginPath();
    let pen = false;
    for (const pt of chartBuffer) {
      const v = pt[s.key];
      if (v === null || pt.t < t0) {
        pen = false;
        continue;
      }
      const px = xFor(pt.t);
      const py = yFor(Math.max(-scale, Math.min(scale, v)));
      if (pen) ctx.lineTo(px, py);
      else ctx.moveTo(px, py);
      pen = true;
    }
    ctx.stroke();
  }
  ctx.restore();
}

function initCharts() {
  const mmCanvas = document.getElementById("chartMm");
  const degCanvas = document.getElementById("chartDeg");
  if (!mmCanvas || !degCanvas) return;
  buildLegend(document.getElementById("legendMm"), MM_SERIES);
  buildLegend(document.getElementById("legendDeg"), DEG_SERIES);

  function frame() {
    drawPanel(mmCanvas, chartTopSeries(), 0.5);
    drawPanel(degCanvas, DEG_SERIES, 0.5);
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}

initCharts();
