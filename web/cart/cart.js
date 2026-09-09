/* Cart shell: one live view + status strip. */

(function () {
  const frame = document.getElementById("viewFrame");
  const tabs = document.querySelectorAll(".cart-tab");
  const elState = document.getElementById("statState");
  const elMode = document.getElementById("statMode");
  const elCam = document.getElementById("statCam");
  const elFps = document.getElementById("statFps");
  const elApi = document.getElementById("statApi");

  const VIEWS = {
    provider: "/provider",
    patient: "/patient",
  };

  function setView(view) {
    if (!VIEWS[view]) return;
    for (const tab of tabs) {
      const on = tab.dataset.view === view;
      tab.classList.toggle("active", on);
      tab.setAttribute("aria-selected", on ? "true" : "false");
    }
    if (!frame.src.endsWith(VIEWS[view])) {
      frame.src = VIEWS[view];
    }
    try {
      history.replaceState(null, "", `#${view}`);
    } catch (_) { /* ignore */ }
  }

  for (const tab of tabs) {
    tab.addEventListener("click", () => setView(tab.dataset.view));
  }

  const hash = (location.hash || "").replace(/^#/, "");
  if (hash === "patient" || hash === "provider") {
    setView(hash);
  }

  function camLabel(camera) {
    if (!camera || typeof camera !== "object") return "—";
    const t = camera.type || "—";
    if (t === "synthetic") return "sim";
    if (t === "picamera2") return "cam";
    if (t === "file") return camera.fixture_id || "file";
    return String(t);
  }

  async function pollStatus() {
    try {
      const s = await apiGet("/api/status");
      elApi.classList.add("ok");
      elApi.classList.remove("warn");
      elState.textContent = s.state || "—";
      elMode.textContent = s.mode || "—";
      elCam.textContent = camLabel(s.camera);
      elFps.textContent =
        s.fps !== undefined && s.fps !== null ? `${Number(s.fps).toFixed(0)} FPS` : "—";
    } catch (_) {
      elApi.classList.remove("ok");
      elApi.classList.add("warn");
      elState.textContent = "offline";
      elMode.textContent = "—";
      elCam.textContent = "—";
      elFps.textContent = "—";
    }
  }

  pollStatus();
  setInterval(pollStatus, 1000);
})();
