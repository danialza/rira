import { contextBridge, ipcRenderer } from "electron";

const ORCH_URL = process.env.ORCHESTRATOR_URL || "http://127.0.0.1:8000";
const ORCH_WS = process.env.ORCHESTRATOR_WS || "ws://127.0.0.1:8000/ws";

contextBridge.exposeInMainWorld("miloApi", {
  orchUrl: ORCH_URL,
  orchWs: ORCH_WS,
  setIgnoreMouse: (ignore: boolean) => ipcRenderer.send("set-ignore-mouse", ignore),
  reportState: (state: string) => ipcRenderer.send("milo-state", state),
  openSessionView: (payload: { slot: string; url?: string; title?: string; mode?: string }) =>
    ipcRenderer.send("session-view", payload),
  onPttToggle: (cb: () => void) => ipcRenderer.on("ptt-toggle", () => cb()),
  onEmergencyStop: (cb: () => void) => ipcRenderer.on("emergency-stop", () => cb()),
  onEscHint: (cb: () => void) => ipcRenderer.on("esc-hint", () => cb()),
  onStageReset: (cb: () => void) => ipcRenderer.on("stage-reset", () => cb()),
  onCursorMove: (
    cb: (pos: { x: number; y: number; winX: number; winY: number }) => void
  ) => ipcRenderer.on("cursor-move", (_e, pos) => cb(pos)),
  // RiRA app window (Activity + Settings) and the "RiRA is driving" glow overlay
  openAppWindow: (tab?: string) => ipcRenderer.send("open-app-window", tab || "activity"),
  openExternal: (url: string) => ipcRenderer.send("open-external", url),
  onAppTab: (cb: (tab: string) => void) => ipcRenderer.on("app-tab", (_e, tab) => cb(tab)),
  onHalo: (cb: (msg: any) => void) => ipcRenderer.on("halo", (_e, msg) => cb(msg)),
});
