// Full-screen, click-through glow shown while RiRA drives this Mac (H holo-desktop).
// Modes: "drive" (violet), "confirm" (amber, waiting for the user's OK), "success" (green flash at the end).
(function initRiraHalo() {
  const body = document.body;
  const win = document.getElementById("win") as HTMLDivElement;
  const winGlow = document.getElementById("win-glow") as HTMLDivElement;
  const label = document.getElementById("win-label") as HTMLDivElement;
  const cursor = document.getElementById("cursor") as HTMLDivElement;
  const cursorGlow = document.getElementById("cursor-glow") as HTMLDivElement;

  let targetX = -200;
  let targetY = -200;
  let curX = -200;
  let curY = -200;
  let appName = "";
  let mode = "drive";

  function labelText(): string {
    if (mode === "confirm") return "RiRA is waiting for your OK";
    if (mode === "success") return "Done";
    return appName ? `RiRA is using ${appName}` : "RiRA is in control";
  }

  function tick(): void {
    // Light smoothing so the ring glides with the agent's pointer instead of jittering.
    curX += (targetX - curX) * 0.35;
    curY += (targetY - curY) * 0.35;
    const t = `translate(${curX.toFixed(1)}px, ${curY.toFixed(1)}px)`;
    cursor.style.transform = t;
    cursorGlow.style.transform = t;
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);

  function place(el: HTMLElement, x: number, y: number, w: number, h: number): void {
    el.style.left = `${x}px`;
    el.style.top = `${y}px`;
    el.style.width = `${w}px`;
    el.style.height = `${h}px`;
  }

  window.miloApi.onHalo((msg: HaloMessage & { mode?: string }) => {
    if (typeof msg.active === "boolean") body.classList.toggle("active", msg.active);
    if (msg.mode && msg.mode !== mode) {
      mode = msg.mode;
      body.dataset.mode = mode;
      label.textContent = labelText();
    }
    if (msg.cursor) {
      targetX = msg.cursor.x;
      targetY = msg.cursor.y;
      if (curX < -100) {
        curX = targetX;
        curY = targetY;
      }
    }
    if (msg.win !== undefined) {
      const w = msg.win;
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      // Only frame windows that are actually on this display (multi-monitor setups).
      const onScreen = w && w.w > 40 && w.h > 40 && w.x < vw - 20 && w.y < vh - 20 && w.x + w.w > 20 && w.y + w.h > 20;
      if (w && onScreen) {
        const pad = 6;
        // Clamp to the display so a maximised / fullscreen window still gets a visible frame.
        const x = Math.max(4, w.x - pad);
        const y = Math.max(4, w.y - pad);
        const r = Math.min(vw - 4, w.x + w.w + pad);
        const b = Math.min(vh - 4, w.y + w.h + pad);
        place(win, x, y, r - x, b - y);
        place(winGlow, x, y, r - x, b - y);
        appName = w.name;
        label.textContent = labelText();
        label.style.left = `${x + 10}px`;
        label.style.top = `${y > 44 ? y - 30 : y + 10}px`; // inside the frame when it touches the top
        win.classList.add("show");
        winGlow.classList.add("show");
        label.classList.add("show");
      } else {
        win.classList.remove("show");
        winGlow.classList.remove("show");
        label.classList.remove("show");
      }
    }
  });
})();
