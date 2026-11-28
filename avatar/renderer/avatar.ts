(function initMiloAvatar() {
  const pill = document.getElementById("milo-pill") as HTMLDivElement;
  const coreShell = document.getElementById("core-shell") as HTMLDivElement;
  const sparkleLayer = document.getElementById("sparkle-layer") as HTMLDivElement;
  const stateBadge = document.getElementById("state-badge") as HTMLSpanElement;
  const hintLine = document.getElementById("hint-line") as HTMLDivElement;

  const faceRig = document.getElementById("face-rig") as unknown as SVGGElement;
  const eyeLeft = document.getElementById("eye-left") as unknown as SVGRectElement;
  const eyeRight = document.getElementById("eye-right") as unknown as SVGRectElement;
  const eyeWrapLeft = document.getElementById("eye-wrap-left") as unknown as SVGGElement;
  const eyeWrapRight = document.getElementById("eye-wrap-right") as unknown as SVGGElement;
  const haloRing = document.getElementById("halo-ring") as HTMLDivElement;

  const waveBars = [0, 1, 2, 3, 4].map(
    (i) => document.getElementById(`wb-${i}`) as HTMLSpanElement
  );

  const confirmCard = document.getElementById("confirm-card") as HTMLDivElement;
  const confirmText = document.getElementById("confirm-text") as HTMLDivElement;
  const btnApprove = document.getElementById("btn-approve") as HTMLButtonElement;
  const btnCancel = document.getElementById("btn-cancel") as HTMLButtonElement;

  const eventToast = document.getElementById("event-toast") as HTMLDivElement;
  const toastPill = document.getElementById("toast-pill") as HTMLSpanElement;
  const toastTitle = document.getElementById("toast-title") as HTMLSpanElement;
  let toastHideTimer: number | null = null;

  let currentState = "idle";
  let activeConfirmId: string | null = null;
  let isRecording = false;
  let discardRecording = false;
  let activeMicStream: MediaStream | null = null;
  let activeScriptNode: ScriptProcessorNode | null = null;
  let pcmFloatChunks: Float32Array[] = [];
  let pcmSampleRate = 44100;
  let micAnimId = 0;
  let ws: WebSocket | null = null;

  function encodeMonoWav16k(chunks: Float32Array[], srcRate: number): Blob {
    let totalLen = 0;
    for (const c of chunks) totalLen += c.length;
    const merged = new Float32Array(totalLen);
    let offset = 0;
    for (const c of chunks) {
      merged.set(c, offset);
      offset += c.length;
    }
    const dstRate = 16000;
    const ratio = srcRate / dstRate;
    const outSamples = Math.max(1, Math.floor(merged.length / ratio));
    const buf = new ArrayBuffer(44 + outSamples * 2);
    const view = new DataView(buf);
    const writeStr = (pos: number, s: string) => {
      for (let i = 0; i < s.length; i++) view.setUint8(pos + i, s.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + outSamples * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // Mono
    view.setUint32(24, dstRate, true);
    view.setUint32(28, dstRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, outSamples * 2, true);
    for (let i = 0; i < outSamples; i++) {
      // Average each source window (cheap low-pass) instead of picking one sample: plain decimation
      // from 44.1/48 kHz aliases 8-24 kHz hiss into the speech band and hurts STT accuracy.
      const start = Math.floor(i * ratio);
      const end = Math.min(merged.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
      let acc = 0;
      for (let j = start; j < end; j++) acc += merged[j];
      const s = Math.max(-1, Math.min(1, acc / (end - start)));
      view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    return new Blob([buf], { type: "audio/wav" });
  }

  let audioCtx: AudioContext | null = null;
  let currentAudio: HTMLAudioElement | null = null;

  // ---------------- 3D Spring Mouse-Tracking & Playful Personality State ----------------
  let targetGazeX = 0;
  let targetGazeY = 0;
  let curGazeX = 0;
  let curGazeY = 0;
  let gazeOverride: { x: number; y: number } | null = null;

  let lastCursorX = 0;
  let lastCursorY = 0;
  let lastMoveTime = Date.now();
  let lastDirX = 0;
  let petFlipTimes: number[] = [];
  let activeMoodTimer: number | null = null;
  let grooveInterval: number | null = null;
  let trickIndex = 0;

  function ensureAudioCtx(): AudioContext {
    if (!audioCtx) {
      audioCtx = new AudioContext();
    }
    if (audioCtx.state === "suspended") {
      audioCtx.resume();
    }
    return audioCtx;
  }

  function resetWaveBars(): void {
    const rest = [5, 8, 11, 8, 5];
    waveBars.forEach((b, i) => {
      if (b) b.style.height = `${rest[i]}px`;
    });
    haloRing.style.opacity = "";
  }
  resetWaveBars();

  function driveWaveFromSpectrum(dataArr: Uint8Array): void {
    const bands = [2, 5, 9, 14, 20];
    let total = 0;
    bands.forEach((binIdx, i) => {
      const v = (dataArr[binIdx] || 0) / 255;
      total += v;
      const h = Math.max(5, Math.min(24, 5 + v * 20));
      if (waveBars[i]) waveBars[i].style.height = `${h.toFixed(1)}px`;
    });
    const avg = total / bands.length;
    haloRing.style.opacity = (0.72 + avg * 0.28).toFixed(2);
  }

  // ---------------- 60fps Smooth Spring Gaze Renderer ----------------
  function renderGazeLoop(): void {
    const isWideMood =
      coreShell.classList.contains("mood-happy") ||
      coreShell.classList.contains("mood-wink");
    const damp = isWideMood ? 0.45 : 1.0;

    const tx = (gazeOverride ? gazeOverride.x : targetGazeX) * damp;
    const ty = (gazeOverride ? gazeOverride.y : targetGazeY) * damp;

    // Smooth spring lerp so eyes glide organically toward cursor without ever clipping orb bounds
    curGazeX += (tx - curGazeX) * 0.16;
    curGazeY += (ty - curGazeY) * 0.16;

    faceRig.setAttribute(
      "transform",
      `translate(${curGazeX.toFixed(2)}, ${curGazeY.toFixed(2)})`
    );

    // Subtle 3D spherical perspective foreshortening on left/right eyes!
    const normX = curGazeX / 4.8; // -1 .. +1
    const leftScaleX = (1 - normX * 0.09).toFixed(3);
    const rightScaleX = (1 + normX * 0.09).toFixed(3);
    eyeWrapLeft.style.transform = `scaleX(${leftScaleX})`;
    eyeWrapLeft.style.transformOrigin = "17.2px 24.7px";
    eyeWrapRight.style.transform = `scaleX(${rightScaleX})`;
    eyeWrapRight.style.transformOrigin = "34.8px 24.7px";

    requestAnimationFrame(renderGazeLoop);
  }
  requestAnimationFrame(renderGazeLoop);

  // ---------------- Playful & Cheerful Animations Engine ----------------
  function clearMoodClasses(): void {
    coreShell.classList.remove(
      "mood-happy",
      "mood-wink",
      "mood-curious",
      "mood-surprised",
      "mood-cozy"
    );
    pill.classList.remove("anim-bounce", "anim-sway", "anim-tilt");
    if (grooveInterval) {
      window.clearInterval(grooveInterval);
      grooveInterval = null;
      if (!currentAudio && !isRecording) resetWaveBars();
    }
    gazeOverride = null;
  }

  function popSparkles(): void {
    sparkleLayer.classList.remove("sparkle-burst");
    // Trigger reflow to restart CSS keyframe cleanly
    void sparkleLayer.offsetWidth;
    sparkleLayer.classList.add("sparkle-burst");
  }

  function playTrick(
    kind: "giggle" | "wink" | "groove" | "notch_peek" | "surprised",
    durationMs: number = 2200
  ): void {
    // Never interrupt active operational states!
    if (currentState !== "idle" && currentState !== "success") return;

    if (activeMoodTimer) window.clearTimeout(activeMoodTimer);
    clearMoodClasses();

    if (kind === "giggle") {
      coreShell.classList.add("mood-happy");
      pill.classList.add("anim-bounce");
      popSparkles();
      stateBadge.textContent = "Happy ✦";
    } else if (kind === "wink") {
      coreShell.classList.add("mood-wink");
      pill.classList.add("anim-tilt");
      popSparkles();
      stateBadge.textContent = "Wink ✧";
    } else if (kind === "groove") {
      coreShell.classList.add("mood-happy");
      pill.classList.add("anim-sway");
      stateBadge.textContent = "Vibing ♪";
      let phase = 0;
      grooveInterval = window.setInterval(() => {
        phase += 0.65;
        waveBars.forEach((b, idx) => {
          const h = 6 + Math.abs(Math.sin(phase + idx * 0.7)) * 16;
          if (b) b.style.height = `${h.toFixed(1)}px`;
        });
      }, 85);
    } else if (kind === "notch_peek") {
      coreShell.classList.add("mood-curious");
      // Peek straight up at the MacBook Notch!
      gazeOverride = { x: 0, y: -5.4 };
      stateBadge.textContent = "Curious";
      window.setTimeout(() => {
        if (gazeOverride) gazeOverride = { x: -3.2, y: -4.8 };
      }, 650);
      window.setTimeout(() => {
        if (gazeOverride) gazeOverride = { x: 3.2, y: -4.8 };
      }, 1250);
    } else if (kind === "surprised") {
      coreShell.classList.add("mood-surprised");
    }

    activeMoodTimer = window.setTimeout(() => {
      clearMoodClasses();
      if (currentState === "idle") {
        stateBadge.textContent = "Ready";
      }
      activeMoodTimer = null;
    }, durationMs);
  }

  // Receive global macOS cursor coordinates from main.ts (works across entire Mac screen!)
  window.miloApi.onCursorMove((pos) => {
    const now = Date.now();
    const rect = coreShell.getBoundingClientRect();
    const orbScreenX = pos.winX + rect.left + rect.width / 2;
    const orbScreenY = pos.winY + rect.top + rect.height / 2;

    const dx = pos.x - orbScreenX;
    const dy = pos.y - orbScreenY;
    const dist = Math.hypot(dx, dy);

    // Smooth hyperbolic saturation kept strictly within inner orb bounds (±4.8px X, ±3.6px Y)
    const scale = Math.min(1, dist / 260);
    const angle = Math.atan2(dy, dx);
    targetGazeX = Math.cos(angle) * 4.8 * scale;
    targetGazeY = Math.sin(angle) * 3.6 * scale;

    // Wake up immediately if Milo was in cozy half-lidded rest!
    if (coreShell.classList.contains("mood-cozy")) {
      coreShell.classList.remove("mood-cozy");
    }

    // Detect playful mouse "petting" / wiggling near Milo (< 165px)!
    const stepDx = pos.x - lastCursorX;
    const speed = Math.hypot(stepDx, pos.y - lastCursorY);
    if (dist < 165 && Math.abs(stepDx) > 6) {
      const dir = stepDx > 0 ? 1 : -1;
      if (lastDirX !== 0 && dir !== lastDirX) {
        petFlipTimes.push(now);
        petFlipTimes = petFlipTimes.filter((t) => now - t < 1200);
        if (petFlipTimes.length >= 3 && !activeMoodTimer) {
          petFlipTimes = [];
          playTrick("giggle", 2400);
        }
      }
      lastDirX = dir;
    } else if (speed > 75 && dist < 340 && !activeMoodTimer && currentState === "idle") {
      // Fast cursor whip right past Milo!
      playTrick("surprised", 850);
    } else if (dist < 115 && !activeMoodTimer && currentState === "idle") {
      coreShell.classList.add("mood-curious");
    } else if (dist >= 115 && !activeMoodTimer) {
      coreShell.classList.remove("mood-curious");
    }

    lastCursorX = pos.x;
    lastCursorY = pos.y;
    lastMoveTime = now;
  });

  // Periodic spontaneous cheerful animations while idle (every ~13s)
  const IDLE_TRICKS: Array<"giggle" | "wink" | "groove" | "notch_peek"> = [
    "giggle",
    "wink",
    "notch_peek",
    "groove",
  ];
  window.setInterval(() => {
    if (currentState !== "idle" || activeMoodTimer || currentAudio || isRecording) return;
    const idleForMs = Date.now() - lastMoveTime;
    if (idleForMs > 28000) {
      // Cozy peaceful half-blink rest if user hasn't touched mouse in ~28s
      coreShell.classList.add("mood-cozy");
      return;
    }
    const pick = IDLE_TRICKS[trickIndex % IDLE_TRICKS.length];
    trickIndex++;
    playTrick(pick, 2300);
  }, 13500);

  // Right-click on Milo capsule plays a cheerful trick on demand!
  // Right-click: open the RiRA app window (Activity + Settings). The menu-bar item can be hidden
  // behind the notch when the menu bar is full, so the capsule is the reliable way in.
  // Shift+right-click keeps the playful tricks for the judges.
  pill.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    if (e.shiftKey) {
      const pick = IDLE_TRICKS[trickIndex % IDLE_TRICKS.length];
      trickIndex++;
      playTrick(pick, 2400);
      return;
    }
    window.miloApi.openAppWindow("activity");
  });

  // ---------------- Audio Chime, Lip-Sync & Voice Recording ----------------
  function playChime(rising: boolean): void {
    try {
      const ctx = ensureAudioCtx();
      const now = ctx.currentTime;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(rising ? 587.33 : 783.99, now);
      osc.frequency.exponentialRampToValueAtTime(rising ? 880.0 : 523.25, now + 0.13);
      gain.gain.setValueAtTime(0.11, now);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.15);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + 0.16);
    } catch (_e) {}
  }

  function bindInteractiveHover(el: HTMLElement): void {
    el.addEventListener("mouseenter", () => window.miloApi.setIgnoreMouse(false));
    el.addEventListener("mouseleave", () => window.miloApi.setIgnoreMouse(true));
  }
  document.querySelectorAll<HTMLElement>(".interactive").forEach(bindInteractiveHover);

  pill.addEventListener("click", () => {
    toggleRecording();
  });

  function setVisualState(state: string): void {
    currentState = state;
    if (state !== "idle") clearMoodClasses();
    // "desktop" = RiRA is driving this Mac via H holo-desktop: looks like "working", but Esc stays unarmed.
    pill.className = `interactive state-${state === "desktop" ? "working" : state}`;

    const labels: Record<string, string> = {
      idle: "Ready",
      listening: "Listening",
      working: "Acting",
      desktop: "On your Mac",
      confirm: "Confirm",
      incident: "SEV-2",
      success: "Verified",
    };
    const hints: Record<string, string> = {
      idle: "⌥ Space · Voice · Right-click: RiRA",
      listening: "Speak · ⌥ Space to send",
      working: "Cloud Browser · Esc Esc to stop",
      desktop: "Driving your Mac · ⌘⇧. to stop",
      confirm: "Say Yes / No · Esc Esc to stop",
      incident: "Incident Open · Ask 'Where are we?'",
      success: "Loop Closed ✦",
    };
    stateBadge.textContent = labels[state] || "Ready";
    hintLine.textContent = hints[state] || hints.idle;
    window.miloApi.reportState(state);

    if (state === "success") {
      popSparkles();
      pill.classList.add("anim-bounce");
      window.setTimeout(() => {
        if (currentState === "success") setVisualState("idle");
      }, 4000);
    }
    if (state !== "confirm" && !(state === "listening" && activeConfirmId)) {
      confirmCard.classList.add("hidden");
      activeConfirmId = null;
    }
    if (state === "listening" && activeConfirmId) {
      hintLine.textContent = "Listening for Yes / No ...";
    }
  }

  // Natural architectural eye blink (occasional playful double-blink!)
  function doBlink(): void {
    eyeLeft.classList.add("blink");
    eyeRight.classList.add("blink");
    window.setTimeout(() => {
      eyeLeft.classList.remove("blink");
      eyeRight.classList.remove("blink");
    }, 125);
  }
  window.setInterval(() => {
    doBlink();
    if (Math.random() < 0.28) {
      window.setTimeout(doBlink, 240);
    }
  }, 3900);

  function playSpeechWithLipSync(audioUrl: string): void {
    if (!audioUrl) return;
    if (currentAudio) {
      currentAudio.pause();
      currentAudio = null;
    }

    const ctx = ensureAudioCtx();
    const audio = new Audio(audioUrl);
    currentAudio = audio;

    const source = ctx.createMediaElementSource(audio);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 64;
    source.connect(analyser);
    analyser.connect(ctx.destination);

    const dataArr = new Uint8Array(analyser.frequencyBinCount);
    let animId = 0;

    function tickWave(): void {
      if (currentAudio !== audio || audio.paused || audio.ended) {
        resetWaveBars();
        return;
      }
      analyser.getByteFrequencyData(dataArr);
      driveWaveFromSpectrum(dataArr);
      animId = requestAnimationFrame(tickWave);
    }

    audio.onplay = () => {
      animId = requestAnimationFrame(tickWave);
    };
    audio.onended = () => {
      cancelAnimationFrame(animId);
      resetWaveBars();
    };
    audio.play().catch((err) => console.warn("[RiRA] Audio play error:", err));
  }

  async function finishMicRecording(): Promise<void> {
    cancelAnimationFrame(micAnimId);
    resetWaveBars();
    if (activeScriptNode) {
      try {
        activeScriptNode.disconnect();
      } catch (_e) {}
      activeScriptNode = null;
    }
    if (activeMicStream) {
      activeMicStream.getTracks().forEach((t) => t.stop());
      activeMicStream = null;
    }
    const chunks = pcmFloatChunks;
    pcmFloatChunks = [];
    if (discardRecording) {
      discardRecording = false;
      return;
    }
    const blob = encodeMonoWav16k(chunks, pcmSampleRate);
    if (blob.size < 1600) {
      setVisualState(activeConfirmId ? "confirm" : "idle");
      return;
    }

    hintLine.textContent = "Processing...";
    const form = new FormData();
    form.append("audio", blob, "turn.wav");

    try {
      const resp = await fetch(`${window.miloApi.orchUrl}/voice/turn`, {
        method: "POST",
        body: form,
      });
      if (!resp.ok && currentState === "listening") {
        setVisualState(activeConfirmId ? "confirm" : "idle");
        hintLine.textContent = "Try again · ⌥ Space";
      }
    } catch (err) {
      console.error("[RiRA] Failed to upload audio turn:", err);
      setVisualState(activeConfirmId ? "confirm" : "idle");
    }
  }

  // ---------------- Hands-free end of speech (voice activity detection) ----------------
  // Press ⌥ Space once and just talk: RiRA learns the room's noise floor in the first ~0.3s, waits for
  // speech, and sends the turn by itself after a short pause. ⌥ Space again still sends immediately.
  const voicePrefs = { autoStop: true, endSilenceMs: 1000 };

  async function refreshVoicePrefs(): Promise<void> {
    try {
      const r = await fetch(`${window.miloApi.orchUrl}/settings/client`);
      const d = await r.json();
      voicePrefs.autoStop = (d.VOICE_AUTO_STOP || "on") !== "off";
      voicePrefs.endSilenceMs = Math.max(500, Math.min(3000, Number(d.VOICE_END_SILENCE_MS) || 1000));
    } catch {
      /* keep the last known prefs */
    }
  }
  void refreshVoicePrefs();

  const vad = {
    startedAt: 0,
    noiseSum: 0,
    noiseFrames: 0,
    threshold: 0.015,
    speechMs: 0,
    speaking: false,
    lastVoiceAt: 0,
    stopping: false,
  };

  function resetVad(): void {
    vad.startedAt = performance.now();
    vad.noiseSum = 0;
    vad.noiseFrames = 0;
    vad.threshold = 0.015;
    vad.speechMs = 0;
    vad.speaking = false;
    vad.lastVoiceAt = 0;
    vad.stopping = false;
  }

  function autoFinish(discard: boolean): void {
    if (!isRecording || vad.stopping) return;
    vad.stopping = true;
    if (discard) discardRecording = true;
    window.setTimeout(() => {
      if (!isRecording) return;
      isRecording = false;
      playChime(false);
      void finishMicRecording().then(() => {
        if (discard) {
          setVisualState(activeConfirmId ? "confirm" : "idle");
          hintLine.textContent = "Didn't hear anything · ⌥ Space";
        }
      });
    }, 0);
  }

  function feedVad(chunk: Float32Array, sampleRate: number): void {
    if (!voicePrefs.autoStop || vad.stopping) return;
    let sum = 0;
    for (let i = 0; i < chunk.length; i++) sum += chunk[i] * chunk[i];
    const rms = Math.sqrt(sum / chunk.length);
    const now = performance.now();
    const elapsed = now - vad.startedAt;
    const chunkMs = (chunk.length / sampleRate) * 1000;

    if (elapsed < 350) {
      // Noise floor (fan, venue hum). Speech must be clearly louder than this.
      vad.noiseSum += rms;
      vad.noiseFrames += 1;
      vad.threshold = Math.max(0.012, (vad.noiseSum / vad.noiseFrames) * 3.0);
      return;
    }
    if (rms > vad.threshold) {
      vad.speechMs += chunkMs;
      vad.lastVoiceAt = now;
      if (vad.speechMs >= 180) vad.speaking = true;
    }
    if (vad.speaking && now - vad.lastVoiceAt >= voicePrefs.endSilenceMs) {
      autoFinish(false); // finished the sentence
    } else if (!vad.speaking && elapsed > 7000) {
      autoFinish(true); // pressed by accident / never spoke
    } else if (elapsed > 25000) {
      autoFinish(false); // hard cap
    }
  }

  async function toggleRecording(): Promise<void> {
    if (isRecording) {
      isRecording = false;
      playChime(false);
      await finishMicRecording();
      return;
    }

    try {
      void refreshVoicePrefs();
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      activeMicStream = stream;
      pcmFloatChunks = [];
      resetVad();

      const ctx = ensureAudioCtx();
      pcmSampleRate = ctx.sampleRate || 44100;
      const micSrc = ctx.createMediaStreamSource(stream);
      const micAnalyser = ctx.createAnalyser();
      micAnalyser.fftSize = 64;
      micSrc.connect(micAnalyser);

      const scriptNode = ctx.createScriptProcessor(4096, 1, 1);
      activeScriptNode = scriptNode;
      scriptNode.onaudioprocess = (ev) => {
        if (!isRecording) return;
        const input = ev.inputBuffer.getChannelData(0);
        pcmFloatChunks.push(new Float32Array(input));
        feedVad(input, ev.inputBuffer.sampleRate || pcmSampleRate);
      };
      micSrc.connect(scriptNode);
      const silentGain = ctx.createGain();
      silentGain.gain.value = 0;
      scriptNode.connect(silentGain);
      silentGain.connect(ctx.destination);

      const micBuf = new Uint8Array(micAnalyser.frequencyBinCount);
      const tickMic = () => {
        if (!isRecording) return;
        micAnalyser.getByteFrequencyData(micBuf);
        driveWaveFromSpectrum(micBuf);
        micAnimId = requestAnimationFrame(tickMic);
      };

      isRecording = true;
      playChime(true);
      setVisualState("listening");
      if (voicePrefs.autoStop) hintLine.textContent = "Listening · I'll send when you pause";
      micAnimId = requestAnimationFrame(tickMic);
    } catch (err) {
      console.error("[RiRA] Mic error:", err);
      hintLine.textContent = "Allow Mic in System Settings";
    }
  }

  async function submitConfirm(approved: boolean): Promise<void> {
    const id = activeConfirmId || "latest";
    activeConfirmId = null;
    confirmCard.classList.add("hidden");
    window.miloApi.setIgnoreMouse(true);
    await fetch(`${window.miloApi.orchUrl}/confirm/${id}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ approved }),
    }).catch(() => {});
  }

  btnApprove.addEventListener("click", () => submitConfirm(true));
  btnCancel.addEventListener("click", () => submitConfirm(false));

  function showToast(kind: "ticket" | "incident", title: string, status: string): void {
    toastPill.textContent =
      status === "solved" || status === "resolved"
        ? status.toUpperCase()
        : kind.toUpperCase();
    toastPill.className =
      "toast-pill " +
      (status === "solved" || status === "resolved"
        ? "solved"
        : kind === "incident"
        ? "incident"
        : "");
    toastTitle.textContent = title;
    eventToast.classList.remove("hidden");
    // Don't let a "SOLVED" from the previous run linger over the next run's confirm card.
    if (toastHideTimer !== null) window.clearTimeout(toastHideTimer);
    toastHideTimer = window.setTimeout(() => {
      eventToast.classList.add("hidden");
      toastHideTimer = null;
    }, status === "solved" || status === "resolved" ? 12000 : 20000);
  }

  function connectWs(): void {
    ws = new WebSocket(window.miloApi.orchWs);

    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        switch (msg.type) {
          case "state":
            setVisualState(msg.state || "idle");
            break;
          case "caption":
            window.miloCaptions.showCaption(msg.original || "", msg.english || "");
            break;
          case "speak":
            if (msg.audio_url) playSpeechWithLipSync(msg.audio_url);
            break;
          case "confirm_request":
            activeConfirmId = msg.id || "latest";
            confirmText.textContent =
              msg.english && msg.english !== msg.text
                ? `${msg.text}\n${msg.english}`
                : msg.text;
            confirmCard.classList.remove("hidden");
            setVisualState("confirm");
            break;
          case "session_view":
            window.miloApi.openSessionView(msg);
            break;
          case "ticket":
            showToast("ticket", `${msg.id} · ${msg.title}`, msg.status || "open");
            break;
          case "incident":
            showToast(
              "incident",
              `${msg.severity || "SEV-2"} ${msg.id} · ${msg.title}`,
              msg.status || "open"
            );
            break;
          case "reset":
            if (currentAudio) currentAudio.pause();
            clearMoodClasses();
            resetWaveBars();
            confirmCard.classList.add("hidden");
            eventToast.classList.add("hidden");
            window.miloCaptions.clearCaption();
            setVisualState("idle");
            playTrick("giggle", 1600);
            break;
        }
      } catch (err) {
        console.warn("[RiRA] Bad WS payload:", err);
      }
    };

    ws.onclose = () => {
      window.setTimeout(connectWs, 1500);
    };
  }

  window.miloApi.onPttToggle(() => toggleRecording());
  window.miloApi.onEscHint(() => {
    const prev = hintLine.textContent;
    hintLine.textContent = "Press Esc again to stop";
    window.setTimeout(() => {
      if (hintLine.textContent === "Press Esc again to stop") hintLine.textContent = prev;
    }, 900);
  });

  window.miloApi.onEmergencyStop(() => {
    if (isRecording) {
      isRecording = false;
      discardRecording = true;
      void finishMicRecording();
    }
    activeConfirmId = null;
    if (currentAudio) currentAudio.pause();
    clearMoodClasses();
    confirmCard.classList.add("hidden");
    setVisualState("idle");
  });
  window.miloApi.onStageReset(() => {
    if (currentAudio) currentAudio.pause();
    clearMoodClasses();
    resetWaveBars();
    confirmCard.classList.add("hidden");
    eventToast.classList.add("hidden");
    window.miloCaptions.clearCaption();
    setVisualState("idle");
    playTrick("giggle", 1600);
  });

  // Greet the user cheerfully right after launch!
  window.setTimeout(() => playTrick("giggle", 2000), 700);

  connectWs();
})();
