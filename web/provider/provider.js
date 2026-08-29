/* Provider interface: live overlay video, auto-detected marker status,
 * camera/detector controls, session controls, tracking metrics.
 * Marker correspondences are acquired automatically by the constellation
 * search — there is no manual assignment flow. */

const el = (id) => document.getElementById(id);

const TRACKING_ACTIVE = new Set(["BASELINING", "TRACKING_GOOD", "TRACKING_DEGRADED", "LOST"]);

let currentState = null; // unknown until first packet/status arrives
let markerIds = [];
let markerInfo = {}; // id -> {visible, u, v} from /api/status
let minMarkers = 4; // refined from /api/config (tracking.min_markers)
let poseRmsLimit = null; // pose.max_reprojection_rms_px from /api/config
let acceptConfidence = 0.8; // constellation.accept_confidence from /api/config

function showMessage(text, isError = true) {
  const m = el("message");
  m.textContent = text;
  m.style.color = isError ? "var(--bad)" : "var(--muted)";
  if (text) setTimeout(() => { if (m.textContent === text) m.textContent = ""; }, 5000);
}

/* ---------------- WebSocket state ---------------- */

connectTrackingWS(onPacket, (status) => {
  el("wsStatus").classList.toggle("connected", status === "connected");
});

function onPacket(p) {
  chartsPush(p);
  setState(p.tracking_state);
  el("fps").textContent = `${fmt(p.fps, 1)} FPS`;
  el("markerCount").textContent = `${p.marker_count}/${markerIds.length || 5}`;
  el("rms").textContent = fmt(p.reprojection_rms_px, 2, " px");
  el("confidence").textContent = fmt(p.confidence, 2);

  const fp = p.filtered_pose;
  el("poseX").textContent = fp ? fmt(fp.x_mm, 2, " mm") : "—";
  el("poseY").textContent = fp ? fmt(fp.y_mm, 2, " mm") : "—";
  el("poseZ").textContent = fp ? fmt(fp.z_mm, 2, " mm") : "—";
  el("poseRoll").textContent = fp ? fmt(fp.roll_deg, 2, "°") : "—";
  el("posePitch").textContent = fp ? fmt(fp.pitch_deg, 2, "°") : "—";
  el("poseYaw").textContent = fp ? fmt(fp.yaw_deg, 2, "°") : "—";
  el("motion").textContent = fmt(p.effective_motion_mm, 2, " mm");

  const rp = p.raw_pose;
  el("rawXYZ").textContent = rp ? `${fmt(rp.x_mm)} / ${fmt(rp.y_mm)} / ${fmt(rp.z_mm)}` : "—";
  el("rawRPY").textContent = rp ? `${fmt(rp.roll_deg)} / ${fmt(rp.pitch_deg)} / ${fmt(rp.yaw_deg)}` : "—";
  el("tDetect").textContent = fmt(p.timing_ms.detect, 1);
  el("tAssoc").textContent = fmt(p.timing_ms.associate, 1);
  el("tPose").textContent = fmt(p.timing_ms.pose, 1);
  el("tTotal").textContent = fmt(p.timing_ms.total, 1);
  el("sessionId").textContent = p.session_id || "—";
  updateAcqStatus(p);
  updateReadyHint(p);
}

/* Live auto-detection status shown in the Markers block header. */
function updateAcqStatus(p) {
  const acq = p.acquisition || {};
  const span = el("acqStatus");
  if (acq.locked) {
    span.textContent = "locked";
    span.className = "acq-status locked";
  } else if (acq.confidence != null) {
    span.textContent = `auto-detecting ${acq.confidence.toFixed(2)} / ${acceptConfidence.toFixed(2)}`;
    span.className = "acq-status";
  } else {
    span.textContent = "auto-detecting…";
    span.className = "acq-status";
  }
}

/* Explain why START TRACKING is unavailable (spec-facing readiness cues). */
function updateReadyHint(p) {
  const hint = el("readyHint");
  if (currentState === "READY" || TRACKING_ACTIVE.has(currentState)) {
    hint.textContent = "";
    return;
  }
  const acq = p.acquisition || {};
  if (!acq.locked) {
    hint.textContent = acq.confidence != null
      ? `auto-detecting — best confidence ${acq.confidence.toFixed(2)} / need ${acceptConfidence.toFixed(2)}`
      : "auto-detecting — searching for fiducials…";
  } else if (p.marker_count < minMarkers) {
    hint.textContent = `not ready — only ${p.marker_count}/${minMarkers} markers visible`;
  } else if (p.rejected_marker_id != null) {
    hint.textContent = `not ready — marker ${p.rejected_marker_id} rejected as outlier`;
  } else if (p.reprojection_rms_px != null && poseRmsLimit != null && p.reprojection_rms_px > poseRmsLimit) {
    hint.textContent = `not ready — pose rms ${p.reprojection_rms_px.toFixed(2)}px > limit ${poseRmsLimit}px`;
  } else if (p.reprojection_rms_px != null) {
    hint.textContent = `not ready — pose unstable (rms ${p.reprojection_rms_px.toFixed(2)}px)`;
  } else {
    hint.textContent = "not ready — pose solve failing";
  }
}

function setState(state) {
  if (state === currentState) return;
  currentState = state;
  const badge = el("stateBadge");
  badge.textContent = state.replace("_", " ");
  badge.className = `badge state-${state}`;
  // Collapse setup controls during active tracking (spec §19.3).
  el("setupPanel").classList.toggle("collapsed", TRACKING_ACTIVE.has(state));
  el("cameraLocked").classList.toggle("hidden", !TRACKING_ACTIVE.has(state));
  refreshButtons();
}

function refreshButtons() {
  el("btnStart").disabled = currentState !== "READY";
  el("btnStop").disabled = !TRACKING_ACTIVE.has(currentState);
  el("btnRezero").disabled = !["TRACKING_GOOD", "TRACKING_DEGRADED"].includes(currentState);
}

/* ---------------- session controls ---------------- */

async function action(path, label) {
  try {
    await apiSend(path, "POST");
    showMessage(`${label} ok`, false);
  } catch (e) {
    showMessage(e.message);
  }
  await refreshStatus();
}

el("btnStart").onclick = () => action("/api/tracking/start", "start");
el("btnStop").onclick = () => action("/api/tracking/stop", "stop");
el("btnRezero").onclick = () => {
  if (confirm("Re-zero the baseline for the active session?")) {
    action("/api/tracking/rezero", "re-zero");
  }
};
el("btnReset").onclick = () => {
  if (confirm("Start a new session? The marker lock will be cleared and any active tracking stopped.")) {
    action("/api/tracking/reset", "new session");
  }
};

/* ---------------- camera / detector controls ---------------- */

el("applyCamera").onclick = async () => {
  try {
    await apiSend("/api/camera/controls", "PUT", {
      exposure_us: parseInt(el("exposure").value, 10) || null,
      analogue_gain: parseFloat(el("gain").value) || null,
    });
    showMessage("camera controls applied", false);
  } catch (e) {
    showMessage(e.message);
  }
};

/* Simulator fixture selector (hidden on picamera2). */
let fixtureOptionsLoaded = false;
let fixtureChanging = false;

async function loadFixtureOptions() {
  try {
    const data = await apiGet("/api/camera/fixtures");
    const label = el("fixtureSourceLabel");
    const sel = el("fixtureSource");
    if (!data.selectable) {
      label.classList.add("hidden");
      return;
    }
    label.classList.remove("hidden");
    const previous = sel.value;
    sel.innerHTML = "";
    for (const opt of data.options || []) {
      const o = document.createElement("option");
      o.value = opt.id;
      const frames = opt.frame_count != null ? ` (${opt.frame_count} frames)` : "";
      o.textContent = (opt.label || opt.id) + frames;
      if (opt.description) o.title = opt.description;
      sel.appendChild(o);
    }
    sel.value = data.current || "default";
    if (sel.selectedIndex < 0 && previous) sel.value = previous;
    fixtureOptionsLoaded = true;
  } catch (e) {
    console.error(e);
  }
}

el("fixtureSource").onchange = async () => {
  if (fixtureChanging) return;
  const id = el("fixtureSource").value;
  fixtureChanging = true;
  el("fixtureSource").disabled = true;
  try {
    await apiSend("/api/camera/source", "POST", { id });
    showMessage(id === "default" ? "live synthetic source" : `fixture ${id}`, false);
    await refreshStatus();
  } catch (e) {
    showMessage(e.message);
    await loadFixtureOptions();
  } finally {
    el("fixtureSource").disabled = false;
    fixtureChanging = false;
  }
};

// The threshold slider lives beside the threshold preview and applies live
// (debounced) so its effect is immediately visible in the binary view.
let thresholdTimer = null;
el("threshold").oninput = () => {
  el("thresholdVal").textContent = el("threshold").value;
  clearTimeout(thresholdTimer);
  thresholdTimer = setTimeout(async () => {
    try {
      await apiSend("/api/config", "PUT", {
        detector: { threshold: parseInt(el("threshold").value, 10) },
      });
    } catch (e) {
      showMessage(e.message);
    }
  }, 200);
};

el("applyDetector").onclick = async () => {
  try {
    await apiSend("/api/config", "PUT", {
      detector: {
        min_area_px: parseFloat(el("minArea").value),
        max_area_px: parseFloat(el("maxArea").value),
        min_circularity: parseFloat(el("minCirc").value),
      },
    });
    showMessage("detector config applied", false);
  } catch (e) {
    showMessage(e.message);
  }
};

/* ---------------- environments (named detector + camera presets) ---------------- */

let envLoading = false;

function updateEnvButtons() {
  const id = el("environmentSelect").value;
  const isDefault = !id || id === "default";
  el("envSave").disabled = isDefault;
  el("envDelete").disabled = isDefault;
}

async function loadEnvironments() {
  try {
    const data = await apiGet("/api/environments");
    const sel = el("environmentSelect");
    const previous = sel.value;
    sel.innerHTML = "";
    for (const env of data.environments || []) {
      const o = document.createElement("option");
      o.value = env.id;
      o.textContent = env.label || env.id;
      sel.appendChild(o);
    }
    const want = data.current || previous || "default";
    sel.value = want;
    if (sel.selectedIndex < 0) sel.value = "default";
    updateEnvButtons();
  } catch (e) {
    console.error(e);
  }
}

async function applySelectedEnvironment() {
  if (envLoading) return;
  const id = el("environmentSelect").value;
  if (!id) return;
  envLoading = true;
  el("environmentSelect").disabled = true;
  try {
    await apiSend(`/api/environments/${encodeURIComponent(id)}/apply`, "POST");
    await loadConfig();
    await refreshStatus();
    showMessage(`loaded environment "${id}"`, false);
  } catch (e) {
    showMessage(e.message);
    await loadEnvironments();
  } finally {
    el("environmentSelect").disabled = false;
    envLoading = false;
    updateEnvButtons();
  }
}

el("environmentSelect").onchange = () => {
  updateEnvButtons();
  applySelectedEnvironment();
};

el("envSave").onclick = async () => {
  const id = el("environmentSelect").value;
  if (!id || id === "default") return;
  try {
    await apiSend(`/api/environments/${encodeURIComponent(id)}`, "PUT");
    await loadEnvironments();
    showMessage(`saved environment "${id}"`, false);
  } catch (e) {
    showMessage(e.message);
  }
};

el("envSaveAs").onclick = async () => {
  const name = prompt("Environment name (letters, numbers, _ or -):");
  if (!name) return;
  const id = name.trim();
  try {
    await apiSend(`/api/environments/${encodeURIComponent(id)}`, "PUT");
    await loadEnvironments();
    el("environmentSelect").value = id;
    updateEnvButtons();
    showMessage(`saved environment "${id}"`, false);
  } catch (e) {
    showMessage(e.message);
  }
};

el("envDelete").onclick = async () => {
  const id = el("environmentSelect").value;
  if (!id || id === "default") return;
  if (!confirm(`Delete environment "${id}"?`)) return;
  try {
    await apiSend(`/api/environments/${encodeURIComponent(id)}`, "DELETE");
    await loadEnvironments();
    showMessage(`deleted environment "${id}"`, false);
  } catch (e) {
    showMessage(e.message);
  }
};

function formatStat(stat, digits) {
  if (!stat || stat.mean == null) return "—";
  if (stat.std == null) return Number(stat.mean).toFixed(digits);
  return `${Number(stat.mean).toFixed(digits)}±${Number(stat.std).toFixed(digits)}`;
}

function updateMarkerStats(stats) {
  const areaEl = el("markerAvgArea");
  const circEl = el("markerAvgCirc");
  const setupEl = el("markerStats");
  if (!stats || !stats.n) {
    if (areaEl) areaEl.textContent = "—";
    if (circEl) circEl.textContent = "—";
    if (setupEl) setupEl.textContent = "Area — · Circ —";
    return;
  }
  const area = formatStat(stats.area_px, 0);
  const circ = formatStat(stats.circularity, 3);
  if (areaEl) areaEl.textContent = `${area} px`;
  if (circEl) circEl.textContent = circ;
  if (setupEl) setupEl.textContent = `Area ${area} px · Circ ${circ} (n=${stats.n})`;
}

/* ---------------- marker status (read-only, auto-detected) ---------------- */

function buildMarkerCells() {
  const wrap = el("markerStatus");
  wrap.innerHTML = "";
  for (const id of markerIds) {
    const cell = document.createElement("div");
    cell.className = "marker-cell";
    cell.dataset.markerId = id;
    const chip = document.createElement("span");
    chip.className = "marker-chip";
    chip.textContent = id;
    const coord = document.createElement("span");
    coord.className = "marker-coord";
    coord.textContent = "—";
    cell.appendChild(chip);
    cell.appendChild(coord);
    wrap.appendChild(cell);
  }
}

function updateMarkerCells() {
  for (const cell of el("markerStatus").children) {
    const info = markerInfo[cell.dataset.markerId] || {};
    cell.querySelector(".marker-chip").classList.toggle("visible", !!info.visible);
    cell.querySelector(".marker-coord").textContent =
      info.u != null ? `${info.u.toFixed(0)}, ${info.v.toFixed(0)}` : "—";
  }
}

el("redetect").onclick = () => action("/api/markers/redetect", "re-detect");

/* ---------------- status / config polling ---------------- */

async function refreshStatus() {
  try {
    const s = await apiGet("/api/status");
    setState(s.state);
    markerInfo = s.markers || {};
    if (markerIds.length === 0 && s.headgear) {
      markerIds = s.headgear.marker_ids;
      buildMarkerCells();
    }
    updateMarkerCells();
    const calibModel = s.calibration && s.calibration.camera_model;
    el("calibWarning").classList.toggle(
      "hidden",
      !(calibModel === "UNCALIBRATED" || calibModel === "synthetic")
    );
    const ctl = s.controls || {};
    if (document.activeElement !== el("exposure") && ctl.exposure_us != null)
      el("exposure").value = ctl.exposure_us;
    if (document.activeElement !== el("gain") && ctl.analogue_gain != null)
      el("gain").value = ctl.analogue_gain;
    updateMarkerStats(s.marker_stats);
    // Keep the fixture dropdown in sync when options first load or source changes.
    if (!fixtureOptionsLoaded) {
      await loadFixtureOptions();
    } else if (
      s.camera &&
      s.camera.source_id &&
      document.activeElement !== el("fixtureSource") &&
      el("fixtureSource").value !== s.camera.source_id
    ) {
      el("fixtureSource").value = s.camera.source_id;
    }
  } catch (e) {
    console.error(e);
  }
}

async function loadConfig() {
  try {
    const c = await apiGet("/api/config");
    minMarkers = c.tracking.min_markers ?? minMarkers;
    poseRmsLimit = c.pose.max_reprojection_rms_px ?? null;
    acceptConfidence = c.constellation?.accept_confidence ?? acceptConfidence;
    el("threshold").value = c.detector.threshold;
    el("thresholdVal").textContent = c.detector.threshold;
    el("minArea").value = c.detector.min_area_px;
    el("maxArea").value = c.detector.max_area_px;
    el("minCirc").value = c.detector.min_circularity;
  } catch (e) {
    console.error(e);
  }
}

loadConfig();
loadEnvironments();
loadFixtureOptions();
refreshStatus();
setInterval(refreshStatus, 2000);
refreshButtons();

/* ---------------- left metrics rail collapse ---------------- */

(function initMetricsCollapse() {
  const pane = el("metricsPane");
  const btn = el("debugToggle");
  if (!pane || !btn) return;
  const KEY = "anchor.provider.metricsCollapsed";
  function apply(collapsed) {
    pane.classList.toggle("collapsed", collapsed);
    btn.textContent = collapsed ? "›" : "‹";
    btn.title = collapsed ? "Expand metrics" : "Collapse metrics";
  }
  apply(localStorage.getItem(KEY) === "1");
  btn.onclick = () => {
    const next = !pane.classList.contains("collapsed");
    apply(next);
    localStorage.setItem(KEY, next ? "1" : "0");
  };
})();

/* ---------------- video / chart vertical split ---------------- */

(function initVideoChartSplit() {
  const pane = document.querySelector(".video-pane");
  const feeds = document.querySelector(".feeds-row");
  const handle = el("vSplit");
  if (!pane || !feeds || !handle) return;

  const STORAGE_KEY = "anchor.provider.feedsFraction";
  const MIN = 0.22;
  const MAX = 0.78;

  function clamp(f) {
    return Math.min(MAX, Math.max(MIN, f));
  }

  function applyFraction(f) {
    f = clamp(f);
    pane.style.setProperty("--feeds-fraction", `${(f * 100).toFixed(2)}%`);
    return f;
  }

  let fraction = clamp(parseFloat(localStorage.getItem(STORAGE_KEY) || "0.52") || 0.52);
  applyFraction(fraction);

  let dragging = false;

  function onPointerDown(ev) {
    if (ev.button != null && ev.button !== 0) return;
    dragging = true;
    handle.classList.add("dragging");
    document.body.classList.add("split-dragging");
    handle.setPointerCapture?.(ev.pointerId);
    ev.preventDefault();
  }

  function onPointerMove(ev) {
    if (!dragging) return;
    const rect = pane.getBoundingClientRect();
    if (rect.height < 1) return;
    // Account for pane padding so the handle tracks the cursor.
    const padTop = parseFloat(getComputedStyle(pane).paddingTop) || 0;
    const y = ev.clientY - rect.top - padTop;
    const usable = rect.height - padTop - (parseFloat(getComputedStyle(pane).paddingBottom) || 0);
    fraction = applyFraction(y / usable);
  }

  function onPointerUp(ev) {
    if (!dragging) return;
    dragging = false;
    handle.classList.remove("dragging");
    document.body.classList.remove("split-dragging");
    try {
      handle.releasePointerCapture?.(ev.pointerId);
    } catch (_) { /* already released */ }
    localStorage.setItem(STORAGE_KEY, String(fraction));
  }

  handle.addEventListener("pointerdown", onPointerDown);
  window.addEventListener("pointermove", onPointerMove);
  window.addEventListener("pointerup", onPointerUp);
  window.addEventListener("pointercancel", onPointerUp);
})();
