interface CursorPosPayload {
  x: number;
  y: number;
  winX: number;
  winY: number;
}

interface MiloBridgeApi {
  orchUrl: string;
  orchWs: string;
  setIgnoreMouse: (ignore: boolean) => void;
  reportState: (state: string) => void;
  openSessionView: (payload: {
    slot: string;
    url?: string;
    title?: string;
    mode?: string;
  }) => void;
  onPttToggle: (cb: () => void) => void;
  onEmergencyStop: (cb: () => void) => void;
  onEscHint: (cb: () => void) => void;
  onStageReset: (cb: () => void) => void;
  onCursorMove: (cb: (pos: CursorPosPayload) => void) => void;
  openAppWindow: (tab?: string) => void;
  openExternal: (url: string) => void;
  onAppTab: (cb: (tab: string) => void) => void;
  onHalo: (cb: (msg: HaloMessage) => void) => void;
}

interface HaloMessage {
  active?: boolean;
  cursor?: { x: number; y: number };
  win?: { x: number; y: number; w: number; h: number; name: string } | null;
}

interface MiloCaptionsController {
  showCaption: (original: string, english?: string) => void;
  clearCaption: () => void;
}

interface Window {
  miloApi: MiloBridgeApi;
  miloCaptions: MiloCaptionsController;
}
