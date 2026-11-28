(function initCaptions() {
  const box = document.getElementById("caption-box") as HTMLDivElement;
  const origEl = document.getElementById("caption-original") as HTMLDivElement;
  const engEl = document.getElementById("caption-english") as HTMLDivElement;
  let hideTimer: number | undefined;

  function hasPersian(s: string): boolean {
    return /[\u0600-\u06FF]/.test(s);
  }

  function showCaption(original: string, english?: string): void {
    if (!original && !english) return;
    if (hideTimer) window.clearTimeout(hideTimer);

    origEl.textContent = original;
    origEl.dir = hasPersian(original) ? "rtl" : "ltr";

    const cleanOrig = (original || "").trim();
    const cleanEng = (english || "").trim();
    if (cleanEng && cleanEng.toLowerCase() !== cleanOrig.toLowerCase()) {
      engEl.textContent = cleanEng;
      engEl.classList.remove("hidden");
    } else {
      engEl.textContent = "";
      engEl.classList.add("hidden");
    }

    box.classList.remove("hidden");
    hideTimer = window.setTimeout(() => {
      box.classList.add("hidden");
    }, 12000);
  }

  function clearCaption(): void {
    if (hideTimer) window.clearTimeout(hideTimer);
    box.classList.add("hidden");
  }

  window.miloCaptions = { showCaption, clearCaption };
})();
