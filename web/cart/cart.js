/* Cart shell: patient view + status strip + exit / shutdown. */

(function () {
  const elState = document.getElementById("statState");
  const btnExit = document.getElementById("btnExit");
  const btnShutdown = document.getElementById("btnShutdown");

  function stateClass(state) {
    if (!state || state === "offline") return "bad";
    if (state === "TRACKING_GOOD" || state === "READY") return "ok";
    if (state.startsWith("TRACKING") || state === "BASELINING") return "warn";
    return "";
  }

  async function pollStatus() {
    try {
      const s = await apiGet("/api/status");
      const state = s.state || "—";
      elState.textContent = state;
      elState.className = `stat ${stateClass(state)}`;
    } catch (_) {
      elState.textContent = "offline";
      elState.className = "stat bad";
    }
  }

  async function exitToDesktop() {
    // Prefer a clean close when Chromium was started as an --app window.
    try {
      window.close();
    } catch (_) { /* ignore */ }
    // Local-only API asks the Pi to stop the kiosk browser process.
    try {
      await apiSend("/api/cart/exit", "POST");
    } catch (_) { /* ignore */ }
    // Last resort: blank the shell so the operator knows the request ran.
    setTimeout(() => {
      document.body.innerHTML =
        '<p style="margin:2rem;font:14px system-ui;color:#8b95a7">Closed. Use the ANCHOR desktop icon to relaunch.</p>';
    }, 400);
  }

  async function shutDownPi() {
    if (!confirm("Shut down this Raspberry Pi?")) return;
    try {
      await apiSend("/api/cart/shutdown", "POST");
      document.body.innerHTML =
        '<p style="margin:2rem;font:14px system-ui;color:#8b95a7">Shutting down…</p>';
    } catch (e) {
      const msg = e && e.message ? String(e.message) : "Shutdown failed";
      if (/not found/i.test(msg)) {
        alert(
          "Shutdown API not loaded. On the Pi run:\n" +
            "  sudo systemctl restart anchor\n" +
            "then try again."
        );
      } else {
        alert(msg);
      }
    }
  }

  btnExit.addEventListener("click", exitToDesktop);
  btnShutdown.addEventListener("click", shutDownPi);
  pollStatus();
  setInterval(pollStatus, 1000);
})();
