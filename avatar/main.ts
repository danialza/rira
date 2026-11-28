import {
  app,
  BrowserWindow,
  globalShortcut,
  ipcMain,
  Menu,
  nativeImage,
  screen,
  shell,
  systemPreferences,
  Tray,
} from "electron";
import { execFile } from "child_process";
import * as path from "path";

const ORCH_URL = process.env.ORCHESTRATOR_URL || "http://127.0.0.1:8000";

let avatarWin: BrowserWindow | null = null;
let appWin: BrowserWindow | null = null;
let haloWin: BrowserWindow | null = null;
let tray: Tray | null = null;
const liveViewWindows: Record<string, BrowserWindow> = {};
let cursorTimer: NodeJS.Timeout | null = null;

async function requestMacMicrophonePermission(): Promise<void> {
  if (process.platform === "darwin") {
    try {
      const status = systemPreferences.getMediaAccessStatus("microphone");
      if (status !== "granted") {
        await systemPreferences.askForMediaAccess("microphone");
      }
    } catch (err) {
      console.warn("[RiRA] Could not request microphone access:", err);
    }
  }
}

// Generous transparent canvas so multi-layer drop shadows, sparkles, bounce, and tilt NEVER clip!
const AVATAR_W = 620;
const AVATAR_H = 440;
const PILL_TOP_PADDING = 38; // matches #root-stack padding-top in styles.css

function avatarPosition(): { x: number; y: number } {
  const display = screen.getPrimaryDisplay();
  const { width, x: boundsX, y: boundsY } = display.bounds;
  const menuBarBottom = Math.max(24, display.workArea.y - boundsY);
  return {
    x: boundsX + Math.round(width / 2 - AVATAR_W / 2),
    y: boundsY + Math.max(0, menuBarBottom + 8 - PILL_TOP_PADDING),
  };
}

// Plugging in the venue projector / changing resolution used to leave the capsule off-centre
// (its position was computed once at launch). Re-centre it under the notch on every display change.
function repositionForDisplays(): void {
  if (avatarWin && !avatarWin.isDestroyed()) {
    const p = avatarPosition();
    avatarWin.setPosition(p.x, p.y, false);
  }
  if (haloWin && !haloWin.isDestroyed()) {
    haloWin.setBounds(screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).bounds);
  }
}

function createAvatarWindow(): void {
  const winWidth = AVATAR_W;
  const winHeight = AVATAR_H;
  const { x: targetX, y: targetY } = avatarPosition();

  avatarWin = new BrowserWindow({
    width: winWidth,
    height: winHeight,
    x: targetX,
    y: targetY,
    transparent: true,
    frame: false,
    resizable: false,
    movable: false,
    hasShadow: false,
    enableLargerThanScreen: true,
    alwaysOnTop: true,
    skipTaskbar: true,
    focusable: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  avatarWin.setAlwaysOnTop(true, "screen-saver");
  // Re-apply position after elevating to screen-saver level so macOS does not clamp targetY below workArea.y
  avatarWin.setPosition(targetX, targetY, false);
  avatarWin.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });

  // CRITICAL MAC TRAP FIX: Let mouse clicks pass through transparent area around the capsule
  // so Chrome tabs and VS Code top command bar remain clickable!
  avatarWin.setIgnoreMouseEvents(true, { forward: true });

  avatarWin.loadFile(path.join(__dirname, "..", "renderer", "index.html"));
}

function startGlobalCursorTracking(): void {
  let lastX = -9999;
  let lastY = -9999;
  cursorTimer = setInterval(() => {
    if (!avatarWin || avatarWin.isDestroyed()) return;
    try {
      const pt = screen.getCursorScreenPoint();
      if (Math.abs(pt.x - lastX) < 1 && Math.abs(pt.y - lastY) < 1) return;
      lastX = pt.x;
      lastY = pt.y;
      const bounds = avatarWin.getBounds();
      avatarWin.webContents.send("cursor-move", {
        x: pt.x,
        y: pt.y,
        winX: bounds.x,
        winY: bounds.y,
      });
    } catch (_e) {
      // ignore transient display query errors
    }
  }, 33);
}

// Live view size (Settings → Behaviour → "Live view size"): small = the old 420×300 thumbnail,
// medium ≈ 36% / large ≈ 46% of the screen width each, so the left (repro / customer) and right
// (MCP admin panel) H windows sit side by side, below the notch capsule, readable from the stage.
let liveViewSize = "large";

async function refreshClientPrefs(): Promise<void> {
  try {
    const d = (await (await fetch(`${ORCH_URL}/settings/client`)).json()) as { LIVE_VIEW_SIZE?: string };
    if (d.LIVE_VIEW_SIZE) liveViewSize = d.LIVE_VIEW_SIZE;
  } catch {
    /* keep last */
  }
}

function liveViewBounds(slot: "left" | "right"): { x: number; y: number; width: number; height: number } {
  const wa = screen.getPrimaryDisplay().workArea;
  if (liveViewSize === "small") {
    const w = 420;
    return { x: slot === "left" ? wa.x + 20 : wa.x + wa.width - w - 20, y: wa.y + 12, width: w, height: 300 };
  }
  const frac = liveViewSize === "medium" ? 0.36 : 0.46;
  const w = Math.round(wa.width * frac);
  const top = wa.y + 96; // just below the capsule
  const h = Math.min(Math.round(w * 0.68), wa.y + wa.height - top - 16);
  return { x: slot === "left" ? wa.x + 16 : wa.x + wa.width - w - 16, y: top, width: w, height: h };
}

function openOrUpdateLiveView(
  slot: "left" | "right",
  url: string,
  title: string,
  stealFocus: boolean = false
): void {
  const { x, y, width: w, height: h } = liveViewBounds(slot);

  let win = liveViewWindows[slot];
  if (!win || win.isDestroyed()) {
    win = new BrowserWindow({
      width: w,
      height: h,
      x,
      y,
      show: false, // Never steal focus from VS Code / Chrome when popping open automated agent views!
      title: title || "RiRA — H Cloud Browser",
      alwaysOnTop: true,
      resizable: true,
      minimizable: false,
      webPreferences: {
        // Persist H platform login cookies across sessions all day!
        partition: "persist:h",
        contextIsolation: true,
        nodeIntegration: false,
      },
    });
    win.setAlwaysOnTop(true, "floating");
    win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
    win.on("closed", () => {
      delete liveViewWindows[slot];
    });
    liveViewWindows[slot] = win;
    if (stealFocus) {
      win.show();
      win.focus();
    } else {
      win.showInactive();
    }
  } else {
    win.setTitle(title || "RiRA — H Cloud Browser");
    if (stealFocus) {
      win.show();
      win.focus();
    } else if (!win.isVisible()) {
      win.showInactive();
    }
  }

  if (win.webContents.getURL() !== url) {
    liveViewTargets[slot] = { url, retried: false };
    win.loadURL(url).catch((err) => {
      console.warn(`[RiRA] Live view (${slot}) load warning:`, err.message);
    });
  }
  if (!liveViewRedirectGuard.has(win)) {
    // platform.hcompany.ai sometimes bounces a deep link (/agents/sessions/<id>) to the dashboard Home
    // (fresh login / org switch). Then the window shows Home instead of the agent. Reload the session once.
    liveViewRedirectGuard.add(win);
    const guardedWin = win;
    guardedWin.webContents.on("did-finish-load", () => {
      const target = liveViewTargets[slot];
      if (!target || target.retried || !target.url.includes("/agents/sessions/")) return;
      const now = guardedWin.webContents.getURL();
      if (now.startsWith("https://platform.hcompany.ai") && !now.includes("/agents/sessions/") && !/login|auth|sign/i.test(now)) {
        target.retried = true;
        setTimeout(() => {
          if (!guardedWin.isDestroyed()) guardedWin.loadURL(target.url).catch(() => {});
        }, 1200);
      }
    });
  }
}

const liveViewTargets: Record<string, { url: string; retried: boolean }> = {};
const liveViewRedirectGuard = new WeakSet<BrowserWindow>();

function closeAllLiveViews(): void {
  for (const key of Object.keys(liveViewWindows)) {
    const w = liveViewWindows[key];
    if (w && !w.isDestroyed()) {
      w.close();
    }
    delete liveViewWindows[key];
  }
}

// ---------------- RiRA app window (Activity + Settings) ----------------
function openAppWindow(tab: string = "activity"): void {
  if (appWin && !appWin.isDestroyed()) {
    appWin.show();
    appWin.focus();
    appWin.webContents.send("app-tab", tab);
    return;
  }
  appWin = new BrowserWindow({
    width: 1000,
    height: 700,
    minWidth: 780,
    minHeight: 520,
    title: "RiRA",
    titleBarStyle: "hiddenInset",
    backgroundColor: "#0e0f14",
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  appWin.loadFile(path.join(__dirname, "..", "renderer", "app.html"), { query: { tab } });
  appWin.once("ready-to-show", () => {
    appWin?.show();
    appWin?.focus();
  });
  // Behave like a normal Mac app (Dock icon, Cmd+Tab) only while the window is open.
  if (process.platform === "darwin" && app.dock) void app.dock.show();
  appWin.on("closed", () => {
    appWin = null;
    if (process.platform === "darwin" && app.dock) app.dock.hide();
  });
}

function stageReset(): void {
  closeAllLiveViews();
  avatarWin?.webContents.send("stage-reset");
  fetch(`${ORCH_URL}/demo/reset`, { method: "POST" }).catch(() => {});
}

async function openDemoLink(page: string): Promise<void> {
  try {
    const d = (await (await fetch(`${ORCH_URL}/settings/client`)).json()) as { links?: Record<string, string> };
    const url = d.links?.[page];
    if (url) await shell.openExternal(url);
  } catch {
    /* orchestrator down */
  }
}

function createTray(): void {
  tray = new Tray(nativeImage.createEmpty());
  tray.setTitle("✦ RiRA");
  tray.setToolTip("RiRA");
  tray.setContextMenu(
    Menu.buildFromTemplate([
      { label: "Open RiRA — Activity", click: () => openAppWindow("activity") },
      { label: "Settings…", click: () => openAppWindow("settings") },
      { type: "separator" },
      { label: "Show Order #1042 page", click: () => void openDemoLink("order") },
      { label: "Show 2009 admin panel", click: () => void openDemoLink("admin") },
      { label: "Show tickets & incident desk", click: () => void openDemoLink("desk") },
      { type: "separator" },
      { label: "Stop everything   ⌘⇧.", click: () => emergencyStop() },
      { label: "Reset stage   ⌘⇧R", click: () => stageReset() },
      { label: "Open RiRA Studio (web console)", click: () => void shell.openExternal(`${ORCH_URL}/console`) },
      { type: "separator" },
      { label: "Quit RiRA", click: () => app.quit() },
    ])
  );
}

ipcMain.on("open-app-window", (_event, tab: string) => openAppWindow(tab || "activity"));
ipcMain.on("open-external", (_event, url: string) => {
  if (typeof url === "string" && /^https?:\/\//.test(url)) void shell.openExternal(url);
});

// ---------------- "RiRA is driving your Mac" glow ----------------
// Shown while the orchestrator reports state "desktop" (H holo-desktop is moving the mouse/keyboard).
// Click-through full-screen window: violet screen edge + glow around the active app + ring around the pointer.
let haloActive = false;
let haloEnabled = true;
let haloCursorTimer: NodeJS.Timeout | null = null;
let haloWindowTimer: NodeJS.Timeout | null = null;
let frontQueryInFlight = false;

// JXA via CoreGraphics window list: frontmost app + its top window bounds, ~0.1s, and unlike
// System Events it needs no Automation permission prompt.
const FRONT_WINDOW_SCRIPT = `
ObjC.import('AppKit'); ObjC.import('CoreGraphics');
(function () {
  const front = $.NSWorkspace.sharedWorkspace.frontmostApplication;
  const pid = front.processIdentifier;
  const list = ObjC.castRefToObject($.CGWindowListCopyWindowInfo($.kCGWindowListOptionOnScreenOnly | $.kCGWindowListExcludeDesktopElements, $.kCGNullWindowID));
  let best = null, fallback = null;
  for (let i = 0; i < list.count; i++) {
    const w = list.objectAtIndex(i);
    if (ObjC.unwrap(w.objectForKey('kCGWindowLayer')) !== 0) continue;
    const owner = ObjC.unwrap(w.objectForKey('kCGWindowOwnerName')) || '';
    if (owner === 'Electron' || owner === 'RiRA') continue;  // RiRA's own windows
    const b = w.objectForKey('kCGWindowBounds');
    const ww = ObjC.unwrap(b.objectForKey('Width')), hh = ObjC.unwrap(b.objectForKey('Height'));
    if (ww < 80 || hh < 60) continue;
    const row = [owner, ObjC.unwrap(b.objectForKey('X')), ObjC.unwrap(b.objectForKey('Y')), ww, hh].join('|');
    if (ObjC.unwrap(w.objectForKey('kCGWindowOwnerPID')) === pid) { best = row; break; }
    if (!fallback) fallback = row;  // RiRA itself is frontmost: glow the top window of the app underneath
  }
  return best || fallback || '';
})();`;

function ensureHaloWindow(): BrowserWindow {
  if (haloWin && !haloWin.isDestroyed()) return haloWin;
  const b = screen.getPrimaryDisplay().bounds;
  haloWin = new BrowserWindow({
    x: b.x,
    y: b.y,
    width: b.width,
    height: b.height,
    transparent: true,
    frame: false,
    focusable: false,
    resizable: false,
    movable: false,
    hasShadow: false,
    skipTaskbar: true,
    enableLargerThanScreen: true,
    alwaysOnTop: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  haloWin.setAlwaysOnTop(true, "screen-saver");
  haloWin.setBounds(b);
  haloWin.setIgnoreMouseEvents(true);
  haloWin.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  haloWin.loadFile(path.join(__dirname, "..", "renderer", "halo.html"));
  haloWin.webContents.on("did-fail-load", (_e, code, desc) => console.warn(`[RiRA glow] load failed ${code} ${desc}`));
  haloWin.on("closed", () => {
    haloWin = null;
  });
  return haloWin;
}

function sendHalo(msg: Record<string, unknown>): void {
  if (haloWin && !haloWin.isDestroyed()) haloWin.webContents.send("halo", msg);
}

function pollFrontWindow(): void {
  if (frontQueryInFlight) return;
  frontQueryInFlight = true;
  execFile("/usr/bin/osascript", ["-l", "JavaScript", "-e", FRONT_WINDOW_SCRIPT], { timeout: 1500 }, (err, stdout) => {
    frontQueryInFlight = false;
    if (!haloActive) return;
    if (err) return sendHalo({ win: null });
    const parts = String(stdout).trim().split("|");
    if (parts.length < 5) return sendHalo({ win: null });
    const b = haloWin && !haloWin.isDestroyed() ? haloWin.getBounds() : { x: 0, y: 0 };
    const [name, x, y, w, h] = [parts[0], ...parts.slice(1, 5).map(Number)] as [string, number, number, number, number];
    sendHalo({ win: { name, x: x - b.x, y: y - b.y, w, h } });
  });
}

let haloMode: "drive" | "confirm" | "success" = "drive";
let haloLastPt = { x: -1, y: -1 };
let haloLastBeat = 0;

function setHaloActive(active: boolean): void {
  if (active === haloActive) return;
  haloActive = active;
  if (active) {
    const win = ensureHaloWindow();
    // Start on the display the pointer is on (multi-monitor), not always the primary one.
    win.setBounds(screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).bounds);
    const start = () => {
      win.showInactive();
      avatarWin?.moveTop(); // keep the capsule (confirm card) above the glow
      sendHalo({ active: true, mode: haloMode });
    };
    if (win.webContents.isLoading()) win.webContents.once("did-finish-load", start);
    else start();
    haloLastPt = { x: -1, y: -1 };
    haloCursorTimer = setInterval(() => {
      if (!haloWin || haloWin.isDestroyed()) return;
      const pt = screen.getCursorScreenPoint();
      // Follow the pointer to whichever display the agent is working on.
      const d = screen.getDisplayNearestPoint(pt).bounds;
      let b = haloWin.getBounds();
      if (d.x !== b.x || d.y !== b.y || d.width !== b.width || d.height !== b.height) {
        haloWin.setBounds(d);
        b = d;
        pollFrontWindow();
      }
      const now = Date.now();
      const moved = pt.x !== haloLastPt.x || pt.y !== haloLastPt.y;
      // Send on movement; otherwise a light heartbeat. `active` + `mode` ride along on every message:
      // a one-off "turn on" can arrive before the overlay page registered its listener (first activation).
      if (moved || now - haloLastBeat > 300) {
        haloLastPt = pt;
        haloLastBeat = now;
        sendHalo({ active: haloActive, mode: haloMode, cursor: { x: pt.x - b.x, y: pt.y - b.y } });
      }
    }, 16);
    pollFrontWindow();
    haloWindowTimer = setInterval(pollFrontWindow, 450);
  } else {
    if (haloCursorTimer) clearInterval(haloCursorTimer);
    if (haloWindowTimer) clearInterval(haloWindowTimer);
    haloCursorTimer = haloWindowTimer = null;
    sendHalo({ active: false, win: null });
    setTimeout(() => {
      if (!haloActive && haloWin && !haloWin.isDestroyed()) haloWin.hide();
    }, 500);
  }
}

async function refreshHaloSetting(): Promise<void> {
  try {
    const r = await fetch(`${ORCH_URL}/settings/client`);
    const d = (await r.json()) as { CURSOR_HALO?: string };
    haloEnabled = (d.CURSOR_HALO || "on") !== "off";
  } catch {
    haloEnabled = true;
  }
}

let desktopTaskActive = false;

const BUSY_STATES = new Set(["listening", "working", "confirm"]);
let escapeArmed = false;

function emergencyStop(): void {
  closeAllLiveViews();
  avatarWin?.webContents.send("emergency-stop");
  fetch(`${ORCH_URL}/stop`, { method: "POST" }).catch(() => {});
}

// Double-Esc (two presses within 0.8s) stops RiRA. A single stray Esc in another app (closing a
// dialog, leaving a field) used to kill a whole running demo; now it only shows a hint on the capsule.
let lastEscAt = 0;
function onEscape(): void {
  const now = Date.now();
  if (now - lastEscAt < 800) {
    lastEscAt = 0;
    emergencyStop();
    return;
  }
  lastEscAt = now;
  avatarWin?.webContents.send("esc-hint");
}

function setEscapeArmed(armed: boolean): void {
  if (armed === escapeArmed) return;
  if (armed) {
    escapeArmed = globalShortcut.register("Escape", onEscape);
  } else {
    globalShortcut.unregister("Escape");
    escapeArmed = false;
  }
}

function applyHalo(): void {
  setHaloActive(desktopTaskActive && haloEnabled);
  if (haloActive) sendHalo({ mode: haloMode });
}

let successFlashTimer: NodeJS.Timeout | null = null;

ipcMain.on("milo-state", (_event, state: string) => {
  setEscapeArmed(BUSY_STATES.has(state));
  if (successFlashTimer) {
    clearTimeout(successFlashTimer);
    successFlashTimer = null;
  }
  if (state === "desktop") {
    // Synchronous on purpose: awaiting the settings fetch here let a quick "idle" (task ended / ⌘⇧.)
    // run first, and the resumed handler then switched the glow back ON — stuck until the next task.
    if (!desktopTaskActive) void refreshHaloSetting().then(applyHalo);
    desktopTaskActive = true;
    haloMode = "drive";
  } else if (state === "confirm" || state === "listening") {
    // A Mac task stays on through its own confirm card and the user answering by voice (amber = waiting for you).
    if (desktopTaskActive && state === "confirm") haloMode = "confirm";
  } else if (state === "success" && desktopTaskActive) {
    // Finish with a short green flash, then fade out.
    desktopTaskActive = false;
    haloMode = "success";
    if (haloActive) sendHalo({ mode: haloMode });
    successFlashTimer = setTimeout(() => {
      successFlashTimer = null;
      haloMode = "drive";
      applyHalo();
    }, 1100);
    return;
  } else {
    desktopTaskActive = false;
    haloMode = "drive";
  }
  applyHalo();
});

ipcMain.on("set-ignore-mouse", (_event, ignore: boolean) => {
  if (avatarWin && !avatarWin.isDestroyed()) {
    avatarWin.setIgnoreMouseEvents(ignore, { forward: true });
  }
});

ipcMain.on(
  "session-view",
  (_event, payload: { slot: string; url?: string; title?: string; mode?: string }) => {
    if (payload.mode === "off") return;
    if (payload.slot === "close" || !payload.url) {
      closeAllLiveViews();
      return;
    }
    if (payload.slot === "left" || payload.slot === "right") {
      const slot = payload.slot;
      // Pick up a size change from Settings before opening (local call, a few ms).
      void refreshClientPrefs().finally(() => openOrUpdateLiveView(slot, payload.url!, payload.title || "H Cloud Session"));
    }
  }
);

app.whenReady().then(async () => {
  if (process.platform === "darwin" && app.dock) {
    app.dock.hide();
  }

  await requestMacMicrophonePermission();
  createAvatarWindow();
  createTray();
  startGlobalCursorTracking();
  screen.on("display-metrics-changed", repositionForDisplays);
  screen.on("display-added", repositionForDisplays);
  screen.on("display-removed", repositionForDisplays);
  void refreshHaloSetting();

  // Cmd+Shift+, : open the RiRA app window on Settings (also in the ✦ RiRA menu-bar menu)
  globalShortcut.register("CommandOrControl+Shift+,", () => openAppWindow("settings"));

  // Option+Space: Toggle Push-To-Talk (with audio chime for blindfolded stage demo!)
  globalShortcut.register("Alt+Space", () => {
    avatarWin?.webContents.send("ptt-toggle");
  });

  // Escape is registered only while Milo is busy (see setEscapeArmed). A permanent global Esc
  // would swallow Esc in every app (VS Code palette, Chrome dialogs) for the whole demo.
  // Cmd+Shift+. is an always-on backup stop shortcut.
  globalShortcut.register("CommandOrControl+Shift+.", emergencyStop);

  // Cmd+Shift+R: 0.5-second full stage reset before going live!
  globalShortcut.register("CommandOrControl+Shift+R", stageReset);

  // Cmd+Shift+H: Morning helper to log into platform.hcompany.ai inside persist:h partition!
  globalShortcut.register("CommandOrControl+Shift+H", () => {
    void refreshClientPrefs().finally(() =>
      openOrUpdateLiveView("right", "https://platform.hcompany.ai", "H Platform Login (persist:h)", true)
    );
  });
  void refreshClientPrefs();

  // Cmd+Shift+G: Open Cognee Cloud Onboarding & Graph Explorer (https://platform.cognee.ai/onboarding)!
  globalShortcut.register("CommandOrControl+Shift+G", () => {
    openOrUpdateLiveView("right", "https://platform.cognee.ai/onboarding", "Cognee Cloud — Knowledge Graph", true);
  });
});

// Closing the Activity/Settings window must not quit RiRA (the capsule + menu-bar icon keep running).
app.on("window-all-closed", () => {
  /* keep running */
});

app.on("will-quit", () => {
  if (cursorTimer) clearInterval(cursorTimer);
  if (haloCursorTimer) clearInterval(haloCursorTimer);
  if (haloWindowTimer) clearInterval(haloWindowTimer);
  globalShortcut.unregisterAll();
});
