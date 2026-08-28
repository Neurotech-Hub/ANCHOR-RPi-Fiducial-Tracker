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
