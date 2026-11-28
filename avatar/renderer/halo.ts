// Full-screen, click-through glow shown while RiRA drives this Mac (H holo-desktop).
(function initRiraHalo() {
  const body = document.body;
  const winBox = document.getElementById("win") as HTMLDivElement;
  const winLabel = document.getElementById("win-label") as HTMLSpanElement;
  const cursor = document.getElementById("cursor") as HTMLDivElement;

  let targetX = -200;
  let targetY = -200;
  let curX = -200;
  let curY = -200;

  function tick(): void {
    // Light smoothing so the ring glides with the agent's pointer instead of jittering.
    curX += (targetX - curX) * 0.35;
    curY += (targetY - curY) * 0.35;
    cursor.style.transform = `translate(${curX.toFixed(1)}px, ${curY.toFixed(1)}px)`;
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);

  window.miloApi.onHalo((msg: HaloMessage) => {
    if (typeof msg.active === "boolean") body.classList.toggle("active", msg.active);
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
      if (w && w.w > 40 && w.h > 40) {
        const pad = 6;
        winBox.style.left = `${w.x - pad}px`;
        winBox.style.top = `${w.y - pad}px`;
        winBox.style.width = `${w.w + pad * 2}px`;
        winBox.style.height = `${w.h + pad * 2}px`;
        winLabel.textContent = `RiRA is using ${w.name}`;
        // Keep the label on screen when the window touches the top edge.
        winLabel.style.top = w.y - pad < 40 ? "8px" : "-30px";
        winBox.classList.add("show");
      } else {
        winBox.classList.remove("show");
      }
    }
  });
})();
