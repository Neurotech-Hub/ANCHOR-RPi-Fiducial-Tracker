/* Provider interface: live overlay video, marker assignment, camera/detector
 * controls, session controls, tracking metrics. */

const el = (id) => document.getElementById(id);

const TRACKING_ACTIVE = new Set(["BASELINING", "TRACKING_GOOD", "TRACKING_DEGRADED", "LOST"]);

let currentState = null; // unknown until first packet/status arrives
let assignMarkerId = null; // marker id being assigned, or null
let markerIds = [];
let assignments = {};
let minMarkers = 4; // refined from /api/config (tracking.min_markers)
let poseRmsLimit = null; // pose.max_reprojection_rms_px from /api/config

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
  const assignedCount = Object.keys(assignments).length;
  el("markerCount").textContent = `${p.marker_count}/${assignedCount || markerIds.length || 5}`;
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
  updateReadyHint(p);
}

/* Explain why START TRACKING is unavailable (spec-facing readiness cues). */
function updateReadyHint(p) {
  const hint = el("readyHint");
  if (currentState === "READY" || TRACKING_ACTIVE.has(currentState)) {
    hint.textContent = "";
    return;
  }
  const assigned = Object.keys(assignments).length;
  if (assigned < minMarkers) {
    hint.textContent = `not ready — assign ${minMarkers - assigned} more marker${minMarkers - assigned === 1 ? "" : "s"}`;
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
  if (!["SETUP", "READY"].includes(state)) stopAssigning();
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
  if (confirm("Start a new session? Marker assignments will be cleared and any active tracking stopped.")) {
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

/* ---------------- marker assignment ---------------- */

function buildMarkerButtons() {
  const wrap = el("markerButtons");
  wrap.innerHTML = "";
  for (const id of markerIds) {
    const cell = document.createElement("div");
    cell.className = "marker-cell";
    const b = document.createElement("button");
    b.textContent = id;
    b.dataset.markerId = id;
    b.onclick = () => {
      if (assignMarkerId === id) { stopAssigning(); return; }
      assignMarkerId = id;
      el("assignHintId").textContent = id;
      el("assignHint").classList.remove("hidden");
      el("video").classList.add("assigning");
      updateMarkerButtons();
    };
    const coord = document.createElement("span");
    coord.className = "marker-coord";
    cell.appendChild(b);
    cell.appendChild(coord);
    wrap.appendChild(cell);
  }
  updateMarkerButtons();
}

function updateMarkerButtons() {
  for (const cell of el("markerButtons").children) {
    const b = cell.querySelector("button");
    const id = b.dataset.markerId;
    b.classList.toggle("active", assignMarkerId !== null && String(assignMarkerId) === id);
    b.classList.toggle("assigned", id in assignments);
    const uv = assignments[id];
    cell.querySelector(".marker-coord").textContent =
      uv ? `${uv[0].toFixed(0)}, ${uv[1].toFixed(0)}` : "—";
  }
}

function stopAssigning() {
  assignMarkerId = null;
  el("assignHint").classList.add("hidden");
  el("video").classList.remove("assigning");
  updateMarkerButtons();
}

el("video").onclick = async (ev) => {
  if (assignMarkerId === null) return;
  const img = el("video");
  const rect = img.getBoundingClientRect();
  // Map click from displayed size to native image pixels.
  const u = ((ev.clientX - rect.left) / rect.width) * img.naturalWidth;
  const v = ((ev.clientY - rect.top) / rect.height) * img.naturalHeight;
  try {
    await apiSend("/api/markers/assign", "POST", { marker_id: assignMarkerId, u, v });
    showMessage(`marker ${assignMarkerId} assigned`, false);
    stopAssigning();
  } catch (e) {
    showMessage(e.message);
  }
  await refreshStatus();
};

el("clearMarkers").onclick = async () => {
  try {
    await apiSend("/api/markers/clear", "POST");
    showMessage("assignments cleared", false);
  } catch (e) {
    showMessage(e.message);
  }
  await refreshStatus();
};

/* ---------------- status / config polling ---------------- */

async function refreshStatus() {
  try {
    const s = await apiGet("/api/status");
    setState(s.state);
    assignments = s.assignments || {};
    if (markerIds.length === 0 && s.headgear) {
      markerIds = s.headgear.marker_ids;
      buildMarkerButtons();
    }
    updateMarkerButtons();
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
  } catch (e) {
    console.error(e);
  }
}

async function loadConfig() {
  try {
    const c = await apiGet("/api/config");
    minMarkers = c.tracking.min_markers ?? minMarkers;
    poseRmsLimit = c.pose.max_reprojection_rms_px ?? null;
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
refreshStatus();
setInterval(refreshStatus, 2000);
refreshButtons();
