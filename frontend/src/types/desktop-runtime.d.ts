import type { GazeTarget } from "./live2d-runtime";
import type { DesktopMediaState } from "./desktopMedia";
import type {
  DesktopAuxWindowRole,
  DesktopLatencyEvent,
  DesktopMicrophoneAudioChunk,
  DesktopMicrophoneDevice,
  DesktopPttEventAck,
  DesktopPttHookStatus,
  DesktopPttKeyBinding,
  DesktopSpoutSenderStatus,
  DesktopWindowVisibilityState,
} from "./desktop";

export interface Ag99DesktopApi {
  readDesktopMediaState: () => Promise<DesktopMediaState | null>;
  onDesktopMediaState: (callback: (state: DesktopMediaState) => void) => () => void;
  readDesktopPresence: (
    request: import("./desktopPresence").DesktopPresenceRequest,
  ) => Promise<import("./desktopPresence").DesktopPresenceSnapshot>;
  getWebControlUrl: () => Promise<string>;
  setWebControlUrl: (value: string) => Promise<string>;
  openWebControlPanel: () => Promise<boolean>;
  getPetCursorTarget: () => Promise<(GazeTarget & {
    x: number;
    y: number;
    localX: number;
    localY: number;
  }) | null>;
  showContextMenu: (position?: {
    x?: number;
    y?: number;
    screenX?: number;
    screenY?: number;
  }) => void;
  setIgnoreMouseEvents: (ignore: boolean) => void;
  startWindowDrag: (screenX: number, screenY: number) => void;
  endWindowDrag: () => void;
  captureDesktopScreenshot: (purpose?: "foreground" | "observation") => Promise<{
    data: Uint8Array;
    mime_type: "image/jpeg";
    source: "screen";
    captured_at: string;
  } | null>;
  publishSpoutFrame: (width: number, height: number, rgba: Uint8Array) => void;
  getSpoutSenderStatus: () => Promise<DesktopSpoutSenderStatus>;
  onSpoutSenderStatus: (
    callback: (status: DesktopSpoutSenderStatus) => void,
  ) => () => void;
  listNativeMicrophones: () => Promise<DesktopMicrophoneDevice[]>;
  startNativeMicrophoneCapture: (
    deviceId: string | null,
  ) => Promise<{ ok: true; sessionId: string } | { ok: false; error: string }>;
  stopNativeMicrophoneCapture: (sessionId: string) => Promise<boolean>;
  flushNativeMicrophoneCapture: (sessionId: string, flushId: string) => Promise<boolean>;
  toggleAuxWindow: (target: DesktopAuxWindowRole) => void;
  toggleSubtitleWindow: () => void;
  closeCurrentWindow: () => void;
  minimizeCurrentWindow: () => void;
  setPttMode: (enabled: boolean, binding?: DesktopPttKeyBinding) => void;
  reportLatencyEvent?: (event: DesktopLatencyEvent) => void;
  getPttHookStatus: () => Promise<DesktopPttHookStatus>;
  restartAsAdministrator: () => Promise<boolean>;
  reportPttEventAck: (ack: DesktopPttEventAck) => void;
  sendRuntimeBridgeMessage: (payload: unknown) => void;
  onRuntimeBridgeMessage: (callback: (payload: unknown) => void) => () => void;
  onIpc: <TPayload = unknown>(
    channel: string,
    callback: (payload: TPayload) => void,
  ) => () => void;
  onPttHookStatus: (
    callback: (payload: DesktopPttHookStatus) => void,
  ) => () => void;
  onNativeMicrophoneChunk: (
    callback: (chunk: DesktopMicrophoneAudioChunk & { sessionId: string }) => void,
  ) => () => void;
  onNativeMicrophoneEnded: (
    callback: (payload: { sessionId: string; reason: string }) => void,
  ) => () => void;
  onNativeMicrophoneError: (
    callback: (payload: { sessionId: string; error: string }) => void,
  ) => () => void;
  onWindowState: (
    callback: (state: DesktopWindowVisibilityState) => void,
  ) => () => void;
  onForceRedraw: (callback: () => void) => () => void;
}

declare global {
  interface Window {
    ag99desktop?: Ag99DesktopApi;
  }
}

export {};
