/* Shared helpers for provider/patient pages. */

/**
 * Connect to /ws/tracking with automatic reconnect.
 * onPacket receives each parsed tracking packet; onStatus receives
 * "connected" | "disconnected".
 */
function connectTrackingWS(onPacket, onStatus) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const url = `${proto}://${location.host}/ws/tracking`;
  let ws = null;

  function open() {
    ws = new WebSocket(url);
    ws.onopen = () => onStatus && onStatus("connected");
    ws.onmessage = (ev) => {
      try {
        onPacket(JSON.parse(ev.data));
      } catch (e) {
        console.error("bad packet", e);
      }
    };
    ws.onclose = () => {
      onStatus && onStatus("disconnected");
      setTimeout(open, 1000);
    };
    ws.onerror = () => ws.close();
  }
  open();
}

async function apiGet(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${path}: ${r.status} ${await r.text()}`);
  return r.json();
}

async function apiSend(path, method, body) {
  const r = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await r.text();
  let data = null;
  try { data = JSON.parse(text); } catch (_) { /* non-JSON error body */ }
  if (!r.ok) {
    const detail = data && data.detail ? data.detail : text;
    throw new Error(detail);
  }
  return data;
}

function fmt(v, digits = 2, suffix = "") {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return v.toFixed(digits) + suffix;
}

/** Format package version "0.1.0" as display "v0.1" (master app version). */
function formatAppVersion(version) {
  if (!version) return null;
  const parts = String(version).split(".");
  const short = parts.length >= 2 ? `${parts[0]}.${parts[1]}` : String(version);
  return `v${short}`;
}

/** "v0.1 by the Neurotech Hub" — provider and patient share this string. */
function neurotechCredit(version) {
  const v = formatAppVersion(version);
  return v ? `${v} by the Neurotech Hub` : "by the Neurotech Hub";
}

/** Fill every element with data-app-credit from /api/status.version. */
async function loadAppCredit() {
  const nodes = document.querySelectorAll("[data-app-credit]");
  if (!nodes.length) return;
  try {
    const s = await apiGet("/api/status");
    const text = neurotechCredit(s.version);
    for (const n of nodes) n.textContent = text;
  } catch (_) {
    for (const n of nodes) n.textContent = "by the Neurotech Hub";
  }
}
