/* Provider interface: live overlay video, auto-detected marker status,
 * camera/detector controls, session controls, tracking metrics.
 * Marker correspondences are acquired automatically by the constellation
 * search — there is no manual assignment flow. */

const el = (id) => document.getElementById(id);

const TRACKING_ACTIVE = new Set(["BASELINING", "TRACKING_GOOD", "TRACKING_DEGRADED", "LOST"]);

let currentState = null; // unknown until first packet/status arrives
let currentMode = "fiducial"; // "fiducial" | "imu" from /api/status and packets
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

/** IMU panel status line (readiness + scan/connect feedback). */
let imuHintStickyUntil = 0;
function showImuHint(text, kind = "", stickyMs = 0) {
  const hint = el("imuHint");
  if (!hint) return;
  hint.textContent = text || "";
  hint.className = "imu-hint" + (kind ? ` ${kind}` : "");
  imuHintStickyUntil = stickyMs > 0 ? performance.now() + stickyMs : 0;
}

/* ---------------- WebSocket state ---------------- */

connectTrackingWS(onPacket, (status) => {
  el("wsStatus").classList.toggle("connected", status === "connected");
});

function onPacket(p) {
  if (p.tracking_mode) applyMode(p.tracking_mode);
  const imuMode = currentMode === "imu";
  chartsPush(p);
  setState(p.tracking_state);
  el("fps").textContent = imuMode ? `${fmt(p.fps, 0)} Hz` : `${fmt(p.fps, 1)} FPS`;
  el("markerCount").textContent = `${p.marker_count}/${markerIds.length || 5}`;
  el("rms").textContent = fmt(p.reprojection_rms_px, 2, " px");
  el("confidence").textContent = fmt(p.confidence, 2);

  const fp = p.filtered_pose;
  el("poseX").textContent = fp && fp.x_mm != null ? fmt(fp.x_mm, 2, " mm") : "—";
  el("poseY").textContent = fp && fp.y_mm != null ? fmt(fp.y_mm, 2, " mm") : "—";
  el("poseZ").textContent = fp && fp.z_mm != null ? fmt(fp.z_mm, 2, " mm") : "—";
  el("poseRoll").textContent = fp ? fmt(fp.roll_deg, 2, "°") : "—";
  el("posePitch").textContent = fp ? fmt(fp.pitch_deg, 2, "°") : "—";
  el("poseYaw").textContent = fp ? fmt(fp.yaw_deg, 2, "°") : "—";
  el("motion").textContent = imuMode
    ? fmt(p.effective_rotation_deg, 2, "°")
    : fmt(p.effective_motion_mm, 2, " mm");
  el("angVel").textContent = fmt(p.angular_velocity_dps, 1, " °/s");
  if (imuMode) updateImuLive(p.imu);

  const rp = p.raw_pose;
  el("rawXYZ").textContent = rp && rp.x_mm != null
    ? `${fmt(rp.x_mm)} / ${fmt(rp.y_mm)} / ${fmt(rp.z_mm)}` : "—";
  el("rawRPY").textContent = rp ? `${fmt(rp.roll_deg)} / ${fmt(rp.pitch_deg)} / ${fmt(rp.yaw_deg)}` : "—";
  el("tDetect").textContent = fmt(p.timing_ms.detect, 1);
  el("tAssoc").textContent = fmt(p.timing_ms.associate, 1);
  el("tPose").textContent = fmt(p.timing_ms.pose, 1);
  el("tTotal").textContent = fmt(p.timing_ms.total, 1);
  el("sessionId").textContent = p.session_id || "—";
  updateAcqStatus(p);
  updateReadyHint(p);
}

/* ---------------- tracking mode (Fiducial | IMU tabs) ---------------- */

/** Reflect the active mode in the UI (does not call the API). */
function applyMode(mode) {
  if (mode === currentMode) return;
  currentMode = mode;
  document.body.classList.toggle("mode-imu", mode === "imu");
  for (const btn of document.querySelectorAll(".mode-tab")) {
    btn.classList.toggle("active", btn.dataset.mode === mode);
  }
  if (typeof chartsSetMode === "function") chartsSetMode(mode);
  el("motionLabel").textContent = mode === "imu" ? "Rotation" : "Motion";
  updateChartsVisibility();
}

async function switchMode(mode) {
  if (mode === currentMode) return;
  if (
    TRACKING_ACTIVE.has(currentState) &&
    !confirm("Switching modes stops the active tracking session. Continue?")
  ) {
    return;
  }
  const tabs = document.querySelectorAll(".mode-tab");
  for (const t of tabs) t.disabled = true;
  try {
    await apiSend("/api/mode", "PUT", { mode });
    applyMode(mode);
    showMessage(`${mode} mode`, false);
    await refreshStatus();
  } catch (e) {
    showMessage(e.message);
  } finally {
    for (const t of tabs) t.disabled = false;
  }
}

for (const btn of document.querySelectorAll(".mode-tab")) {
  btn.addEventListener("click", () => switchMode(btn.dataset.mode));
}

/* Live auto-detection status shown in the Markers block header. */
function updateAcqStatus(p) {
  if (currentMode === "imu") return; // markers block is hidden in IMU mode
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
    if (currentMode === "imu") showImuHint("");
    return;
  }
  if (currentMode === "imu") {
    // Keep the footer clear of IMU setup guidance — it lives next to Scan/Connect.
    hint.textContent = "";
    if (performance.now() < imuHintStickyUntil) return;
    const imu = p.imu || {};
    if (imu.connected) {
      showImuHint("waiting for IMU samples…");
    } else if (imu.connecting) {
      showImuHint("connecting to IMU…");
    } else {
      showImuHint("scan and connect an IMU device to enable tracking");
    }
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
  const tracking = TRACKING_ACTIVE.has(state);
  // Collapse setup controls during active tracking (spec §19.3).
  el("setupPanel").classList.toggle("collapsed", tracking);
  el("cameraLocked").classList.toggle("hidden", !tracking);
  updateChartsVisibility();
  refreshButtons();
}

/** Fiducial plots only during a session; IMU plots as soon as a device is live. */
function updateChartsVisibility() {
  const tracking = TRACKING_ACTIVE.has(currentState);
  const show = tracking || currentMode === "imu";
  document.querySelector(".video-pane")?.classList.toggle("charts-hidden", !show);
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

/** Apply on blur / change (Enter), skipping no-op repeats from blur+change. */
function bindCommit(ids, applyFn) {
  let lastKey = null;
  let inflight = false;
  const commit = async () => {
    const key = ids.map((id) => el(id).value).join("\0");
    if (key === lastKey || inflight) return;
    inflight = true;
    try {
      await applyFn();
      lastKey = key;
    } catch (e) {
      showMessage(e.message);
    } finally {
      inflight = false;
    }
  };
  for (const id of ids) {
    const node = el(id);
    node.addEventListener("change", commit);
    node.addEventListener("blur", commit);
  }
  return {
    /** Seed so the first blur after loadConfig does not re-PUT identical values. */
    sync() {
      lastKey = ids.map((id) => el(id).value).join("\0");
    },
  };
}

const cameraCommit = bindCommit(["exposure", "gain"], async () => {
  await apiSend("/api/camera/controls", "PUT", {
    exposure_us: parseInt(el("exposure").value, 10) || null,
    analogue_gain: parseFloat(el("gain").value) || null,
  });
});

const detectorCommit = bindCommit(["minArea", "maxArea", "minCirc"], async () => {
  await apiSend("/api/config", "PUT", {
    detector: {
      min_area_px: parseFloat(el("minArea").value),
      max_area_px: parseFloat(el("maxArea").value),
      min_circularity: parseFloat(el("minCirc").value),
    },
  });
});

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
  if (!stats || !stats.n) {
    if (areaEl) areaEl.textContent = "—";
    if (circEl) circEl.textContent = "—";
    return;
  }
  if (areaEl) areaEl.textContent = `${formatStat(stats.area_px, 0)} px`;
  if (circEl) circEl.textContent = formatStat(stats.circularity, 3);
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

/* ---------------- IMU device panel (BLE scan / connect) ---------------- */

/** Fast-changing IMU readouts driven by WebSocket packets. */
function updateImuLive(imu) {
  if (!imu) return;
  el("imuConnState").textContent = imu.connected
    ? "connected"
    : imu.connecting ? "connecting…" : "disconnected";
  el("imuRateLive").textContent = imu.rate_hz ? `${imu.rate_hz} Hz` : "—";
}

/** Setup-panel IMU details refreshed from /api/status polling. */
function updateImuPanel(imu) {
  if (!imu) return;
  updateImuLive(imu);
  const span = el("imuAcqStatus");
  if (imu.connected) {
    span.textContent = imu.device_name || "connected";
    span.className = "acq-status locked";
  } else {
    span.textContent = imu.connecting ? "connecting…" : "disconnected";
    span.className = "acq-status";
  }
  const lines = [];
  if (imu.device_name || imu.device_address) {
    lines.push(`${imu.device_name || "device"} — ${imu.device_address || ""}`);
  }
  if (imu.serial) lines.push(`serial ${imu.serial}${imu.firmware ? ` · ${imu.firmware}` : ""}`);
  if (imu.connected && imu.last_sample_age_ms != null) {
    lines.push(`last sample ${imu.last_sample_age_ms} ms ago · ${imu.packets} packets`
      + (imu.dropped_batches ? ` · ${imu.dropped_batches} dropped` : ""));
  }
  if (imu.error) lines.push(`error: ${imu.error}`);
  el("imuDetail").textContent = lines.join("\n");
  if (document.activeElement !== el("imuRate") && imu.rate_hz) {
    el("imuRate").value = String(imu.rate_hz);
  }
}

let imuScanning = false;

el("imuScan").onclick = async () => {
  if (imuScanning) return;
  imuScanning = true;
  const btn = el("imuScan");
  btn.disabled = true;
  btn.textContent = "Scanning…";
  showImuHint("scanning for Movesense devices…");
  try {
    const data = await apiGet("/api/imu/scan");
    const sel = el("imuDevices");
    const previous = sel.value;
    sel.innerHTML = "";
    const devices = data.devices || [];
    if (!devices.length) {
      const o = document.createElement("option");
      o.value = "";
      o.textContent = "— no Movesense devices found —";
      sel.appendChild(o);
      showImuHint("no Movesense devices found — is the sensor awake?", "err", 8000);
    } else {
      for (const d of devices) {
        const o = document.createElement("option");
        o.value = d.address;
        o.dataset.name = d.name || "";
        o.textContent = d.rssi != null ? `${d.name} (${d.rssi} dBm)` : d.name;
        sel.appendChild(o);
      }
      if (previous) sel.value = previous;
      if (sel.selectedIndex < 0) sel.selectedIndex = 0;
      showImuHint(
        `found ${devices.length} device${devices.length > 1 ? "s" : ""} — select one and Connect`,
        "ok",
        10000
      );
    }
  } catch (e) {
    showImuHint(e.message, "err", 8000);
  } finally {
    imuScanning = false;
    btn.disabled = false;
    btn.textContent = "Scan";
  }
};

el("imuConnect").onclick = async () => {
  const sel = el("imuDevices");
  const address = sel.value;
  if (!address) {
    showImuHint("scan and select a device first", "err", 5000);
    return;
  }
  const name = sel.selectedOptions[0]?.dataset.name || null;
  try {
    await apiSend("/api/imu/connect", "POST", { address, name });
    showImuHint("connecting…", "", 15000);
    await refreshStatus();
  } catch (e) {
    showImuHint(e.message, "err", 8000);
  }
};

el("imuDisconnect").onclick = async () => {
  try {
    await apiSend("/api/imu/disconnect", "POST");
    showImuHint("disconnected", "", 4000);
    await refreshStatus();
  } catch (e) {
    showImuHint(e.message, "err", 8000);
  }
};

el("imuRate").onchange = async () => {
  try {
    await apiSend("/api/config", "PUT", {
      imu: { sample_rate_hz: parseInt(el("imuRate").value, 10) },
    });
    showImuHint(`sample rate ${el("imuRate").value} Hz`, "ok", 4000);
  } catch (e) {
    showImuHint(e.message, "err", 8000);
  }
};

/* ---------------- status / config polling ---------------- */

async function refreshStatus() {
  try {
    const s = await apiGet("/api/status");
    if (s.mode) applyMode(s.mode);
    setState(s.state);
    if (s.imu) updateImuPanel(s.imu);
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
    if (document.activeElement !== el("exposure") && document.activeElement !== el("gain")) {
      cameraCommit.sync();
    }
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
    detectorCommit.sync();
    const boundaryEl = el("patientBoundary");
    if (boundaryEl && c.feedback?.boundary_mm != null) {
      if (document.activeElement !== boundaryEl) {
        boundaryEl.value = c.feedback.boundary_mm;
      }
      patientBoundaryCommit?.sync();
    }
    const boundaryDegEl = el("patientBoundaryDeg");
    if (boundaryDegEl && c.imu?.feedback?.boundary_deg != null) {
      if (document.activeElement !== boundaryDegEl) {
        boundaryDegEl.value = c.imu.feedback.boundary_deg;
      }
      patientBoundaryDegCommit?.sync();
    }
    if (c.imu?.sample_rate_hz != null && document.activeElement !== el("imuRate")) {
      el("imuRate").value = String(c.imu.sample_rate_hz);
    }
    const rollCheck = el("imuRollingBaseline");
    const rollWin = el("imuRollingBaselineS");
    if (rollCheck && document.activeElement !== rollCheck) {
      rollCheck.checked = !!c.imu?.rolling_baseline;
    }
    if (rollWin && c.imu?.rolling_baseline_s != null && document.activeElement !== rollWin) {
      rollWin.value = c.imu.rolling_baseline_s;
      imuRollingWindowCommit?.sync();
    }
  } catch (e) {
    console.error(e);
  }
}

loadConfig();
loadEnvironments();
loadFixtureOptions();
loadAppCredit();
refreshStatus();
setInterval(refreshStatus, 2000);
refreshButtons();

/* ---------------- overlay draw toggles ---------------- */

let patientBoundaryCommit = null;
let patientBoundaryDegCommit = null;
let imuRollingWindowCommit = null;

(function initOverlayOptions() {
  const skeleton = el("ovSkeleton");
  const numbers = el("ovNumbers");
  const statistics = el("ovStatistics");
  const providerTrail = el("ovProviderTrail");
  const patientTrail = el("ovPatientTrail");
  const patientRingLabels = el("ovPatientRingLabels");
  const patientTimeseries = el("ovPatientTimeseries");
  const patientBoundary = el("patientBoundary");
  if (!skeleton || !numbers || !statistics || !providerTrail || !patientTrail || !patientRingLabels || !patientTimeseries || !patientBoundary) {
    return;
  }

  const KEY = "anchor.provider.overlay";
  const defaults = {
    provider: { skeleton: true, numbers: true, statistics: false, trail: false },
    patient: { trail: false, ring_labels: false, timeseries: false },
  };

  function normalize(raw) {
    // Migrate flat v1 prefs ({skeleton, numbers, statistics}) if present.
    if (raw && (raw.provider || raw.patient)) {
      return {
        provider: { ...defaults.provider, ...(raw.provider || {}) },
        patient: { ...defaults.patient, ...(raw.patient || {}) },
      };
    }
    if (raw && (raw.skeleton != null || raw.numbers != null || raw.statistics != null)) {
      return {
        provider: {
          ...defaults.provider,
          skeleton: raw.skeleton ?? defaults.provider.skeleton,
          numbers: raw.numbers ?? defaults.provider.numbers,
          statistics: raw.statistics ?? defaults.provider.statistics,
        },
        patient: { ...defaults.patient },
      };
    }
    return {
      provider: { ...defaults.provider },
      patient: { ...defaults.patient },
    };
  }

  function readLocal() {
    try {
      const raw = localStorage.getItem(KEY);
      if (!raw) return normalize(null);
      return normalize(JSON.parse(raw));
    } catch (_) {
      return normalize(null);
    }
  }

  function applyToUi(opts) {
    skeleton.checked = !!opts.provider.skeleton;
    numbers.checked = !!opts.provider.numbers;
    statistics.checked = !!opts.provider.statistics;
    providerTrail.checked = !!opts.provider.trail;
    patientTrail.checked = !!opts.patient.trail;
    patientRingLabels.checked = !!opts.patient.ring_labels;
    patientTimeseries.checked = !!opts.patient.timeseries;
  }

  function currentFromUi() {
    return {
      provider: {
        skeleton: skeleton.checked,
        numbers: numbers.checked,
        statistics: statistics.checked,
        trail: providerTrail.checked,
      },
      patient: {
        trail: patientTrail.checked,
        ring_labels: patientRingLabels.checked,
        timeseries: patientTimeseries.checked,
      },
    };
  }

  async function push(opts) {
    localStorage.setItem(KEY, JSON.stringify(opts));
    try {
      await apiSend("/api/overlay", "PUT", opts);
    } catch (e) {
      showMessage(e.message);
    }
  }

  applyToUi(readLocal());
  push(currentFromUi());

  for (const box of [skeleton, numbers, statistics, providerTrail, patientTrail, patientRingLabels, patientTimeseries]) {
    box.addEventListener("change", () => push(currentFromUi()));
  }

  // Boundary is feedback config (not overlay prefs); apply on blur/change.
  patientBoundaryCommit = bindCommit(["patientBoundary"], async () => {
    const v = parseFloat(patientBoundary.value);
    if (!(v > 0)) throw new Error("boundary must be > 0 mm");
    await apiSend("/api/config", "PUT", { feedback: { boundary_mm: v } });
  });
  if (!patientBoundary.value) patientBoundary.value = "50";
  patientBoundaryCommit.sync();

  // IMU-mode boundary (degrees of head rotation on the outer ring).
  const patientBoundaryDeg = el("patientBoundaryDeg");
  if (patientBoundaryDeg) {
    patientBoundaryDegCommit = bindCommit(["patientBoundaryDeg"], async () => {
      const v = parseFloat(patientBoundaryDeg.value);
      if (!(v > 0)) throw new Error("boundary must be > 0°");
      await apiSend("/api/config", "PUT", { imu: { feedback: { boundary_deg: v } } });
    });
    if (!patientBoundaryDeg.value) patientBoundaryDeg.value = "20";
    patientBoundaryDegCommit.sync();
  }
})();

(function initImuRollingBaseline() {
  const box = el("imuRollingBaseline");
  const win = el("imuRollingBaselineS");
  if (!box || !win) return;
  if (!win.value) win.value = "3";

  async function push(partial) {
    await apiSend("/api/config", "PUT", { imu: partial });
  }

  box.addEventListener("change", async () => {
    try {
      await push({ rolling_baseline: box.checked });
    } catch (e) {
      showMessage(e.message);
    }
  });

  imuRollingWindowCommit = bindCommit(["imuRollingBaselineS"], async () => {
    const v = parseFloat(win.value);
    if (!(v >= 0.5 && v <= 30)) throw new Error("rolling window must be 0.5–30 s");
    await push({ rolling_baseline_s: v });
  });
  imuRollingWindowCommit.sync();
})();

/* ---------------- provider UI screenshot ---------------- */

(function initSnapshot() {
  const btn = el("btnSnapshot");
  const nameEl = el("snapFilename");
  if (!btn || !nameEl || typeof html2canvas !== "function") return;

  let hideTimer = null;

  function stampName() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, "0");
    return (
      `anchor-provider-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}` +
      `-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}.png`
    );
  }

  function showFilename(name) {
    nameEl.textContent = name;
    nameEl.classList.add("show");
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      nameEl.classList.remove("show");
    }, 2500);
  }

  btn.addEventListener("click", async () => {
    if (btn.disabled) return;
    btn.disabled = true;
    const filename = stampName();
    try {
      const canvas = await html2canvas(document.body, {
        backgroundColor: getComputedStyle(document.body).backgroundColor || "#101318",
        useCORS: true,
        allowTaint: true,
        scale: Math.min(window.devicePixelRatio || 1, 2),
        logging: false,
        // Keep the live video frames; ignore only the ephemeral filename chip.
        ignoreElements: (node) => node === nameEl,
      });
      const blob = await new Promise((resolve, reject) => {
        canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("screenshot encode failed"))), "image/png");
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showFilename(filename);
    } catch (e) {
      showMessage(e.message || "screenshot failed");
    } finally {
      btn.disabled = false;
    }
  });
})();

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

/* ---------------- camera / threshold feed swap ---------------- */

(function initFeedSwap() {
  const mainSlot = el("mainFeedSlot");
  const sideSlot = el("sideFeedSlot");
  const camera = el("cameraPane");
  const thresh = el("threshPane");
  if (!mainSlot || !sideSlot || !camera || !thresh) return;

  const KEY = "anchor.provider.feedsSwapped";
  let swapped = localStorage.getItem(KEY) === "1";

  function apply() {
    if (swapped) {
      mainSlot.appendChild(thresh);
      sideSlot.appendChild(camera);
    } else {
      mainSlot.appendChild(camera);
      sideSlot.appendChild(thresh);
    }
    document.body.classList.toggle("feeds-swapped", swapped);
  }

  function toggle() {
    swapped = !swapped;
    localStorage.setItem(KEY, swapped ? "1" : "0");
    apply();
  }

  for (const btn of document.querySelectorAll(".feed-swap")) {
    btn.addEventListener("click", toggle);
  }
  apply();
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
