import { app, BrowserWindow, desktopCapturer, globalShortcut, ipcMain, powerMonitor, screen, session } from "electron";
import { spawn } from "node:child_process";
import { join } from "node:path";
import { appendDesktopLatencyEvent, flushDesktopLatencyLog } from "./desktop-latency-log";
import { MenuManager } from "./menu-manager";
import { WindowManager } from "./window-manager";
import { WebControlLauncher } from "./web-control-launcher";
import { setupNativeMicrophoneIpc } from "./native-microphone";
import { registerEsp32DisplayIpc, shutdownEsp32DisplayBridge } from "./esp32-display-bridge";
import { startDevInputApi, type DevInputApiHandle } from "./dev-input-api";
import { SpoutSender } from "./spout-sender";
import { createDesktopPresenceMonitor } from "./desktop-presence";
import { startDesktopMediaMonitor, type DesktopMediaMonitor } from "./desktop-media";
import type { DesktopMediaState } from "../../src/types/desktopMedia";
import type {
  DesktopPttEventAck,
  DesktopPttEventKind,
  DesktopPttEventPayload,
  DesktopPttHookStatus,
  DesktopPttKeyBinding,
  DesktopSpoutSenderStatus,
} from "../../src/types/desktop";

let windowManager: WindowManager;
let menuManager: MenuManager;
let webControl: WebControlLauncher;
let spoutSender: SpoutSender | null = null;
let desktopPresence: ReturnType<typeof createDesktopPresenceMonitor> | null = null;
let desktopMedia: DesktopMediaMonitor | null = null;
let latestDesktopMediaState: DesktopMediaState | null = null;
let devInputApi: DevInputApiHandle | null = null;
const WM_DWMCOMPOSITIONCHANGED = 0x031e;
const WINDOW_RECOVERY_DEBOUNCE_MS = 5000;
const DEV_INPUT_API_PORT = 17899;

app.commandLine.appendSwitch("enable-media-stream");

if (!app.isPackaged) {
  app.setPath("userData", join(app.getPath("appData"), "ag99live-frontend-dev"));
}

// ── Global keyboard hook for PTT ───────────────────────────────────

let uiohookModule: Record<string, unknown> | null = null;
let globalPttEnabled = false;
let globalPttKeycode: number | null = 29;
let globalPttHookStarted = false;
let globalPttListenersInstalled = false;
let globalPttListenerGeneration = 0;
let globalPttPressed = false;
let globalPttEventSerial = 0;
let lastPttHookStatus: DesktopPttHookStatus = buildPttHookStatus({
  available: true,
  enabled: false,
  keycode: globalPttKeycode,
  reason: "",
});
const recentPttEvents = new Map<string, DesktopPttEventPayload>();
const MAX_RECENT_PTT_EVENTS = 20;

interface UiohookController {
  on: (event: string, callback: (event: { keycode: number }) => void) => void;
  start: () => void;
  stop: () => void;
}

function loadUiohook(): Record<string, unknown> | null {
  if (uiohookModule) {
    return uiohookModule;
  }
  try {
    uiohookModule = require("uiohook-napi");
  } catch (err) {
    const reason = err instanceof Error ? err.message : "uiohook_unavailable";
    console.warn("[PTT] uiohook-napi unavailable, global PTT disabled.", err);
    uiohookModule = null;
    publishPttHookStatus({
      available: false,
      enabled: false,
      keycode: globalPttKeycode,
      reason,
    });
  }
  return uiohookModule;
}

function resolveUiohookController(uiohook: Record<string, unknown>): UiohookController | null {
  const hook = uiohook.uIOhook;
  if (!hook || typeof hook !== "object") {
    publishPttHookFailure("uiohook_invalid_export");
    return null;
  }

  const maybeHook = hook as Partial<UiohookController>;
  if (
    typeof maybeHook.on !== "function"
    || typeof maybeHook.start !== "function"
    || typeof maybeHook.stop !== "function"
  ) {
    publishPttHookFailure("uiohook_invalid_controller");
    return null;
  }

  return maybeHook as UiohookController;
}

function startGlobalPttHook(): void {
  if (!globalPttKeycode) {
    console.warn("[PTT] global keyboard hook disabled for unmapped key binding.");
    publishPttHookStatus({
      available: false,
      enabled: false,
      keycode: null,
      reason: "unmapped_key_binding",
    });
    return;
  }
  const uiohook = loadUiohook();
  if (!uiohook) {
    return;
  }
  globalPttEnabled = true;
  if (globalPttHookStarted) {
    publishPttHookStatus({
      available: true,
      enabled: true,
      keycode: globalPttKeycode,
      reason: "",
    });
    return;
  }
  const hook = resolveUiohookController(uiohook);
  if (!hook) {
    globalPttEnabled = false;
    return;
  }
  if (!globalPttListenersInstalled) {
    const listenerGeneration = ++globalPttListenerGeneration;
    try {
      hook.on("keydown", (event) => {
        if (listenerGeneration !== globalPttListenerGeneration) return;
        if (!globalPttEnabled) return;
        if (event.keycode === globalPttKeycode) {
          if (globalPttPressed) return;
          globalPttPressed = true;
          sendGlobalPttEvent("keydown", event.keycode);
        }
      });
      hook.on("keyup", (event) => {
        if (listenerGeneration !== globalPttListenerGeneration) return;
        if (!globalPttEnabled) return;
        if (event.keycode === globalPttKeycode) {
          globalPttPressed = false;
          sendGlobalPttEvent("keyup", event.keycode);
        }
      });
      globalPttListenersInstalled = true;
    } catch (err) {
      const reason = err instanceof Error ? err.message : "uiohook_listener_registration_failed";
      console.warn("[PTT] failed to register global keyboard listeners.", err);
      globalPttEnabled = false;
      globalPttListenerGeneration += 1;
      publishPttHookFailure(reason);
      return;
    }
  }
  try {
    hook.start();
    globalPttHookStarted = true;
  } catch (err) {
    const reason = err instanceof Error ? err.message : "uiohook_start_failed";
    console.warn("[PTT] failed to start global keyboard hook.", err);
    globalPttEnabled = false;
    publishPttHookStatus({
      available: false,
      enabled: false,
      keycode: globalPttKeycode,
      reason,
    });
    return;
  }
  publishPttHookStatus({
    available: true,
    enabled: true,
    keycode: globalPttKeycode,
    reason: "",
  });
  console.info("[PTT] global keyboard hook started");
}

function stopGlobalPttHook(): void {
  const uiohook = uiohookModule;
  globalPttEnabled = false;
  globalPttPressed = false;
  if (!uiohook) {
    publishPttHookStatus({
      available: false,
      enabled: false,
      keycode: globalPttKeycode,
      reason: lastPttHookStatus.reason || "uiohook_unavailable",
    });
    return;
  }
  const hook = resolveUiohookController(uiohook);
  if (!hook) {
    return;
  }
  if (!globalPttHookStarted) {
    publishPttHookStatus({
      available: true,
      enabled: false,
      keycode: globalPttKeycode,
      reason: "",
    });
    return;
  }
  try {
    hook.stop();
    globalPttHookStarted = false;
  } catch (err) {
    console.warn("[PTT] failed to stop global keyboard hook.", err);
  }
  publishPttHookStatus({
    available: true,
    enabled: false,
    keycode: globalPttKeycode,
    reason: "",
  });
  console.info("[PTT] global keyboard hook stopped");
}

function buildPttHookStatus(
  input: Omit<DesktopPttHookStatus, "updatedAt">,
): DesktopPttHookStatus {
  return {
    ...input,
    updatedAt: new Date().toISOString(),
  };
}

function publishPttHookStatus(
  input: Omit<DesktopPttHookStatus, "updatedAt">,
): void {
  lastPttHookStatus = buildPttHookStatus(input);
  broadcastToAllWindows("desktop:ptt-hook-status", lastPttHookStatus);
}

function publishPttHookFailure(reason: string): void {
  publishPttHookStatus({
    available: false,
    enabled: false,
    keycode: globalPttKeycode,
    reason,
  });
}

function broadcastToAllWindows(channel: string, payload: unknown): void {
  for (const currentWindow of BrowserWindow.getAllWindows()) {
    if (!currentWindow.isDestroyed()) {
      currentWindow.webContents.send(channel, payload);
    }
  }
}

function broadcastToOtherWindows(
  sender: Electron.WebContents,
  channel: string,
  payload: unknown,
): void {
  for (const currentWindow of BrowserWindow.getAllWindows()) {
    if (
      !currentWindow.isDestroyed()
      && currentWindow.webContents !== sender
    ) {
      currentWindow.webContents.send(channel, payload);
    }
  }
}

function sendSpoutSenderStatus(status: DesktopSpoutSenderStatus): void {
  const pet = windowManager?.getWindow("pet");
  if (!pet || pet.isDestroyed() || pet.webContents.isDestroyed()) {
    return;
  }
  pet.webContents.send("desktop:spout-sender-status", status);
}

function notifyPetSystemResumed(): void {
  const pet = windowManager.getWindow("pet");
  if (pet && !pet.isDestroyed() && !pet.webContents.isDestroyed()) {
    pet.webContents.send("desktop:system-resumed");
  }
}

function normalizePttKeycode(binding: unknown): number | null {
  if (!binding || typeof binding !== "object") {
    return 29;
  }

  const keycode = (binding as Partial<DesktopPttKeyBinding>).uiohookKeycode;
  return typeof keycode === "number" && Number.isInteger(keycode) && keycode > 0
    ? keycode
    : null;
}

function restartAsAdministrator(): boolean {
  if (process.platform !== "win32") {
    return false;
  }
  const executable = app.getPath("exe").replace(/'/g, "''");
  const argumentsList = process.argv.slice(1)
    .map((argument) => `'${argument.replace(/'/g, "''")}'`)
    .join(",");
  const script = `Start-Process -FilePath '${executable}' -ArgumentList ${argumentsList || "@()"} -Verb RunAs`;
  try {
    const child = spawn("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", script], {
      detached: true,
      stdio: "ignore",
      windowsHide: true,
    });
    child.unref();
    return true;
  } catch (error) {
    console.warn("[PTT] failed to request administrator restart.", error);
    return false;
  }
}

function sendGlobalPttEvent(kind: DesktopPttEventKind, keycode: number): void {
  const pet = windowManager?.getWindow("pet");
  const payload: DesktopPttEventPayload = {
    eventId: `ptt:${Date.now()}:${++globalPttEventSerial}`,
    kind,
    keycode,
    createdAt: new Date().toISOString(),
  };
  recentPttEvents.set(payload.eventId, payload);
  trimRecentPttEvents();

  const ready = Boolean(pet && !pet.isDestroyed());
  console.info(
    "[PTT] global %s matched keycode=%s event=%s petReady=%s",
    kind,
    keycode,
    payload.eventId,
    ready,
  );

  if (!pet || pet.isDestroyed()) {
    console.warn("[PTT] event=%s not delivered: pet window unavailable", payload.eventId);
    return;
  }

  pet.webContents.send(`desktop:ptt-${kind}`, payload);
}

function trimRecentPttEvents(): void {
  while (recentPttEvents.size > MAX_RECENT_PTT_EVENTS) {
    const oldest = recentPttEvents.keys().next().value;
    if (!oldest) {
      return;
    }
    recentPttEvents.delete(oldest);
  }
}

function recordPttAck(ack: unknown): void {
  if (!isDesktopPttEventAck(ack)) {
    console.warn("[PTT] ignored malformed ack", ack);
    return;
  }

  const eventPayload = recentPttEvents.get(ack.eventId);
  const latencyMs = eventPayload
    ? Date.now() - Date.parse(eventPayload.createdAt)
    : null;
  console.info(
    "[PTT] ack event=%s kind=%s status=%s latencyMs=%s message=%s",
    ack.eventId,
    ack.kind,
    ack.status,
    latencyMs ?? "unknown",
    ack.message ?? "",
  );

  if (ack.status !== "received") {
    recentPttEvents.delete(ack.eventId);
  }
}

function isDesktopPttEventAck(value: unknown): value is DesktopPttEventAck {
  if (!value || typeof value !== "object") {
    return false;
  }

  const raw = value as Partial<DesktopPttEventAck>;
  return (
    typeof raw.eventId === "string"
    && (raw.kind === "keydown" || raw.kind === "keyup")
    && (
      raw.status === "received"
      || raw.status === "started"
      || raw.status === "stopped"
      || raw.status === "discarded"
      || raw.status === "ignored"
      || raw.status === "failed"
    )
    && typeof raw.timestamp === "string"
  );
}

function isEnvFlagEnabled(name: string): boolean {
  const raw = process.env[name];
  if (!raw) {
    return false;
  }

  const normalized = raw.trim().toLowerCase();
  return normalized === "1" || normalized === "true" || normalized === "yes" || normalized === "on";
}

if (process.platform === "win32") {
  if (isEnvFlagEnabled("AG99_DISABLE_DIRECT_COMPOSITION")) {
    app.commandLine.appendSwitch("disable-direct-composition");
  }

  // Keep GPU enabled by default to avoid heavy CPU fallback rendering.
  // Enable this only when explicitly diagnosing transparent window artifacts.
  if (isEnvFlagEnabled("AG99_DISABLE_GPU")) {
    app.disableHardwareAcceleration();
    app.commandLine.appendSwitch("disable-gpu");
    app.commandLine.appendSwitch("disable-gpu-compositing");
  }
}

function watchWindowShortcuts(window: BrowserWindow): void {
  window.webContents.on(
    "render-process-gone",
    (_event, details) => {
      windowManager?.cancelWindowDrag(window);
      if (!app.isPackaged) {
        console.error(`[renderer] process gone: ${details.reason}`);
      }
    },
  );

  window.webContents.on("before-input-event", (event, input) => {
    if (input.type !== "keyDown") {
      return;
    }

    const isReloadShortcut =
      input.code === "KeyR" && (input.control || input.meta);
    if (isReloadShortcut && app.isPackaged) {
      event.preventDefault();
      return;
    }

    if (!app.isPackaged && (input.code === "F12" || (input.code === "KeyI" && input.control && input.shift))) {
      event.preventDefault();
      if (window.webContents.isDevToolsOpened()) {
        window.webContents.closeDevTools();
      } else {
        window.webContents.openDevTools({ mode: "detach" });
      }
      return;
    }
    if (!app.isPackaged && input.code === "F5") {
      event.preventDefault();
      window.webContents.reload();
      return;
    }
  });
}

function setupIpc(): void {
  ipcMain.handle("desktop:read-media-state", (event) => {
    const petWindow = windowManager.getWindow("pet");
    if (!petWindow || petWindow.isDestroyed() || petWindow.webContents !== event.sender) {
      throw new Error("desktop_media_sender_invalid");
    }
    return latestDesktopMediaState;
  });
  ipcMain.handle("desktop:read-presence", (event, request: unknown) => {
    const petWindow = windowManager.getWindow("pet");
    if (!petWindow || petWindow.isDestroyed() || petWindow.webContents !== event.sender) {
      throw new Error("desktop_presence_sender_invalid");
    }
    if (!desktopPresence) throw new Error("desktop_presence_unavailable");
    return desktopPresence.read(request);
  });
  const requireSettingsSender = (sender: Electron.WebContents): void => {
    if (!(["pet", "settings"] as const).some((role) =>
      windowManager.getWindow(role)?.webContents === sender,
    )) {
      throw new Error("desktop_setting_unsupported");
    }
  };
  ipcMain.handle("desktop:get-web-control-url", (event) => {
    requireSettingsSender(event.sender);
    return webControl.getUrl();
  });
  ipcMain.handle("desktop:set-web-control-url", (event, value: unknown) => {
    requireSettingsSender(event.sender);
    return webControl.setUrl(value);
  });
  ipcMain.handle("desktop:open-web-control", () => webControl.open());

  ipcMain.handle("desktop:get-spout-sender-status", (event) => {
    const petWindow = windowManager.getWindow("pet");
    if (!petWindow || petWindow.isDestroyed() || petWindow.webContents !== event.sender) {
      return {
        ready: false,
        writeBlocked: false,
        unavailable: true,
        canPublish: false,
        revision: 0,
      } satisfies DesktopSpoutSenderStatus;
    }
    return spoutSender?.getStatus() ?? {
      ready: false,
      writeBlocked: false,
      unavailable: true,
      canPublish: false,
      revision: 0,
    };
  });

  ipcMain.on("desktop:publish-spout-frame", (event, width: unknown, height: unknown, rgba: unknown) => {
    const petWindow = windowManager.getWindow("pet");
    if (!petWindow || petWindow.isDestroyed() || petWindow.webContents !== event.sender) {
      return;
    }
    spoutSender?.publishFrame(width, height, rgba);
  });

  ipcMain.handle("desktop:get-pet-cursor-target", async () => {
    const petWindow = windowManager.getWindow("pet");
    if (!petWindow || petWindow.isDestroyed() || !petWindow.isVisible()) {
      return null;
    }
    const cursor = screen.getCursorScreenPoint();
    const bounds = petWindow.getBounds();
    const horizontalRatio = Math.max(
      -1,
      Math.min(
        1,
        (cursor.x - (bounds.x + bounds.width / 2)) / Math.max(1, bounds.width * 1.5),
      ),
    );
    // Screen y increases downwards. The model's positive vertical target is up.
    const verticalRatio = Math.max(-1, Math.min(1,
      (bounds.y + bounds.height / 2 - cursor.y) / Math.max(1, bounds.height * 1.5),
    ));
    return {
      x: cursor.x,
      y: cursor.y,
      localX: cursor.x - bounds.x,
      localY: cursor.y - bounds.y,
      horizontalRatio,
      verticalRatio,
    };
  });

  ipcMain.on("desktop:runtime-bridge-message", (event, payload: unknown) => {
    broadcastToOtherWindows(
      event.sender,
      "desktop:runtime-bridge-message",
      payload,
    );
  });

  ipcMain.on("desktop:toggle-aux-window", (_event, target) => {
    if (target === "settings") {
      windowManager.toggleAuxWindow(target);
    }
  });

  ipcMain.on("desktop:toggle-subtitle-window", () => {
    windowManager.toggleSubtitleWindow();
  });

  ipcMain.on("desktop:close-current-window", (event) => {
    windowManager.closeCurrentWindow(BrowserWindow.fromWebContents(event.sender));
  });

  ipcMain.on("desktop:minimize-current-window", (event) => {
    windowManager.minimizeCurrentWindow(BrowserWindow.fromWebContents(event.sender));
  });

  ipcMain.on("desktop:set-ignore-mouse-events", (event, ignore) => {
    windowManager.setIgnoreMouseEvents(
      BrowserWindow.fromWebContents(event.sender),
      Boolean(ignore),
    );
  });

  ipcMain.on("desktop:start-window-drag", (event, screenX, screenY) => {
    windowManager.startWindowDrag(
      BrowserWindow.fromWebContents(event.sender),
      screenX,
      screenY,
    );
  });

  ipcMain.on("desktop:end-window-drag", (event) => {
    windowManager.endWindowDrag(BrowserWindow.fromWebContents(event.sender));
  });

  ipcMain.on("desktop:set-ptt-mode", (_event, enabled: boolean, binding?: DesktopPttKeyBinding) => {
    globalPttKeycode = normalizePttKeycode(binding);
    globalPttPressed = false;
    console.info("[PTT] set mode enabled=%s keycode=%s", Boolean(enabled), globalPttKeycode ?? "unmapped");
    windowManager.setPetWindowFocusEnabled(enabled);
    if (enabled) {
      if (globalPttKeycode) {
        startGlobalPttHook();
      } else {
        stopGlobalPttHook();
      }
    } else {
      stopGlobalPttHook();
    }
  });

  ipcMain.on("desktop:latency-event", (event, payload: unknown) => {
    const petWindow = windowManager.getWindow("pet");
    if (!petWindow || petWindow.isDestroyed() || petWindow.webContents !== event.sender) {
      return;
    }
    void appendDesktopLatencyEvent(payload).catch((error: unknown) => {
      console.warn("[Latency] failed to persist desktop timing event.", error);
    });
  });

  ipcMain.handle("desktop:get-ptt-hook-status", async () => lastPttHookStatus);

  ipcMain.handle("desktop:restart-as-administrator", async () => {
    const requested = restartAsAdministrator();
    if (requested) {
      setTimeout(() => app.quit(), 150);
    }
    return requested;
  });

  ipcMain.on("desktop:ptt-event-ack", (_event, ack: unknown) => {
    recordPttAck(ack);
  });

  ipcMain.handle("desktop:capture-screen-image", async (_event, requestedPurpose?: unknown) => {
    const purpose = requestedPurpose === "observation" ? "observation" : "foreground";
    const captureStartedAt = performance.now();
    const primaryDisplayId = String(screen.getPrimaryDisplay().id);
    const sourceCaptureStartedAt = performance.now();
    const sources = await desktopCapturer.getSources({
      types: ["screen"],
      // This IPC path is retained as a compatibility fallback. The normal
      // observation path uses the long-lived display stream below.
      thumbnailSize: { width: 1024, height: 576 },
      fetchWindowIcons: false,
    });
    const sourceCaptureMs = performance.now() - sourceCaptureStartedAt;
    const selectedSource = sources.find((source) => source.display_id === primaryDisplayId)
      ?? sources[0]
      ?? null;

    if (!selectedSource || selectedSource.thumbnail.isEmpty()) {
      if (purpose === "observation") {
        console.info(
          `[DesktopCapture] purpose=observation result=empty sources=${sources.length} `
          + `getSourcesMs=${sourceCaptureMs.toFixed(1)} `
          + `totalMs=${(performance.now() - captureStartedAt).toFixed(1)}`,
        );
      }
      return null;
    }

    const encodeStartedAt = performance.now();
    const jpegBuffer = selectedSource.thumbnail.toJPEG(62);
    if (purpose === "observation") {
      console.info(
        `[DesktopCapture] purpose=observation result=ok sources=${sources.length} `
        + `getSourcesMs=${sourceCaptureMs.toFixed(1)} `
        + `jpegEncodeMs=${(performance.now() - encodeStartedAt).toFixed(1)} `
        + `bytes=${jpegBuffer.byteLength} `
        + `elapsedBeforeReturnMs=${(performance.now() - captureStartedAt).toFixed(1)}`,
      );
    }
    return {
      data: new Uint8Array(jpegBuffer),
      mime_type: "image/jpeg",
      source: "screen",
      captured_at: new Date().toISOString(),
    };
  });
}

function setupMediaPermissions(): void {
  session.defaultSession.setPermissionCheckHandler((_webContents, permission, _origin, details) => {
    if (permission !== "media") {
      return false;
    }

    return isAudioMediaPermissionCheck(details);
  });

  session.defaultSession.setPermissionRequestHandler((_webContents, permission, callback, details) => {
    if (permission !== "media") {
      callback(false);
      return;
    }

    callback(isAudioOnlyMediaRequest(details));
  });
}

/**
 * Select a screen once for a renderer-owned display stream. Reusing that
 * stream keeps repeated observation requests out of the main-process JPEG
 * encoding path, which otherwise can stall native window input handling.
 */
function setupDesktopDisplayMediaCapture(): void {
  session.defaultSession.setDisplayMediaRequestHandler((_request, callback) => {
    void desktopCapturer.getSources({
      types: ["screen"],
      thumbnailSize: { width: 1, height: 1 },
      fetchWindowIcons: false,
    }).then((sources) => {
      const primaryDisplayId = String(screen.getPrimaryDisplay().id);
      const source = sources.find((candidate) => candidate.display_id === primaryDisplayId)
        ?? sources[0]
        ?? null;
      if (!source) {
        console.warn("[DesktopCapture] No screen source available for display media.");
        callback({});
        return;
      }
      callback({ video: source });
    }).catch((error: unknown) => {
      console.warn("[DesktopCapture] Failed to select display media source.", error);
      callback({});
    });
  }, { useSystemPicker: false });
}

function getRequestedMediaTypes(details: unknown): string[] {
  if (!details || typeof details !== "object") {
    return [];
  }

  const mediaTypes = (details as { mediaTypes?: unknown }).mediaTypes;
  return Array.isArray(mediaTypes)
    ? mediaTypes.filter((item): item is string => typeof item === "string")
    : [];
}

function getRequestedMediaType(details: unknown): string {
  if (!details || typeof details !== "object") {
    return "";
  }

  const mediaType = (details as { mediaType?: unknown }).mediaType;
  return typeof mediaType === "string" ? mediaType : "";
}

function isAudioMediaPermissionCheck(details: unknown): boolean {
  const mediaType = getRequestedMediaType(details);
  return mediaType === "audio" || mediaType === "unknown" || mediaType === "";
}

function isAudioOnlyMediaRequest(details: unknown): boolean {
  const mediaTypes = getRequestedMediaTypes(details);
  if (mediaTypes.length > 0) {
    return mediaTypes.includes("audio") && !mediaTypes.includes("video");
  }

  const mediaType = getRequestedMediaType(details);
  return mediaType === "audio";
}

function setupTransparentWindowRecovery(): (window: BrowserWindow) => void {
  if (
    process.platform !== "win32"
    || isEnvFlagEnabled("AG99_DISABLE_WINDOW_RECOVERY")
    || isEnvFlagEnabled("AG99_DISABLE_GPU")
  ) {
    return () => {
      // No-op recovery hook on unsupported platforms or when disabled by env.
    };
  }

  let lastRecoveryAt = 0;
  const recoverTransparentWindows = (reason: string): void => {
    if (!windowManager) {
      return;
    }

    const now = Date.now();
    if (now - lastRecoveryAt < WINDOW_RECOVERY_DEBOUNCE_MS) {
      return;
    }

    const didRecover = windowManager.recoverTransparentWindows(reason);
    if (!didRecover) {
      return;
    }

    lastRecoveryAt = now;
    console.warn(`[window-recovery] Triggered: ${reason}`);
  };

  app.on("child-process-gone", (_event, details) => {
    const processType = String(details?.type ?? "").toLowerCase();
    if (!processType.includes("gpu")) {
      return;
    }
    recoverTransparentWindows(`GPU process gone (${processType})`);
  });

  app.on("gpu-info-update", () => {
    const status = app.getGPUFeatureStatus();
    const gpuCompositingStatus = String(status.gpu_compositing ?? "").toLowerCase();
    if (gpuCompositingStatus !== "disabled") {
      return;
    }
    recoverTransparentWindows("GPU compositing disabled");
  });

  return (window: BrowserWindow) => {
    if (window.isDestroyed()) {
      return;
    }

    try {
      window.hookWindowMessage(WM_DWMCOMPOSITIONCHANGED, () => {
        recoverTransparentWindows("DWM composition changed");
      });
    } catch (error) {
      console.warn("[window-recovery] Failed to hook DWM composition change", error);
      return;
    }

    window.once("closed", () => {
      try {
        window.unhookWindowMessage(WM_DWMCOMPOSITIONCHANGED);
      } catch {
        // Ignore if the native window handle is already unavailable.
      }
    });
  };
}

app.whenReady().then(async () => {
  if (process.platform === "win32") {
    app.setAppUserModelId("ag99live.desktop");
  }

  const attachRecoveryHook = setupTransparentWindowRecovery();
  setupMediaPermissions();
  setupDesktopDisplayMediaCapture();
  app.on("browser-window-created", (_, window) => {
    watchWindowShortcuts(window);
    attachRecoveryHook(window);
  });

  windowManager = new WindowManager();
  webControl = new WebControlLauncher(app.getPath("userData"));
  await webControl.initialize();
  menuManager = new MenuManager(windowManager, webControl);
  void menuManager;
  spoutSender = new SpoutSender(sendSpoutSenderStatus);
  spoutSender.start();
  windowManager.createWindows();
  powerMonitor.on("resume", notifyPetSystemResumed);
  desktopPresence = createDesktopPresenceMonitor();
  setupIpc();
  desktopMedia = startDesktopMediaMonitor((state) => {
    latestDesktopMediaState = state;
    broadcastToAllWindows("desktop:media-state", state);
  });
  setupNativeMicrophoneIpc();
  registerEsp32DisplayIpc();
  if (!app.isPackaged) {
    devInputApi = startDevInputApi({
      port: DEV_INPUT_API_PORT,
      sendCommand: (command) => {
        broadcastToAllWindows("desktop:runtime-bridge-message", {
          kind: "command",
          command,
        });
      },
    });
  }

  if (!app.isPackaged) {
    globalShortcut.register("CommandOrControl+Shift+L", () => {
      const focused = BrowserWindow.getFocusedWindow();
      const target = focused ?? windowManager.getWindow("pet");
      if (target && !target.isDestroyed()) {
        if (target.webContents.isDevToolsOpened()) {
          target.webContents.closeDevTools();
        } else {
          target.webContents.openDevTools({ mode: "detach" });
        }
      }
    });
  }

  app.on("activate", () => {
    if (!windowManager.getWindow("pet")) {
      windowManager.createWindows();
      return;
    }

    windowManager.getWindow("pet")?.show();
  });

}).catch((error: unknown) => {
  console.error("[main] startup failed", error);
  app.exit(1);
});

let quitAfterLatencyFlush = false;
let drainingLatencyOnQuit = false;
app.on("before-quit", (event) => {
  if (!quitAfterLatencyFlush) {
    event.preventDefault();
    if (!drainingLatencyOnQuit) {
      drainingLatencyOnQuit = true;
      void flushDesktopLatencyLog()
        .catch((error: unknown) => {
          console.warn("[Latency] failed to flush desktop timing log during quit.", error);
        })
        .finally(() => {
          quitAfterLatencyFlush = true;
          app.quit();
        });
    }
    return;
  }
  desktopPresence?.stop();
  desktopMedia?.stop();
  powerMonitor.removeListener("resume", notifyPetSystemResumed);
  windowManager?.markAppQuitting();
  menuManager?.dispose();
  spoutSender?.stop();
  void shutdownEsp32DisplayBridge();
  void devInputApi?.close();
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});
