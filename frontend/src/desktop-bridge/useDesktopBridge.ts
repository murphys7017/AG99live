import {
  inject,
  reactive,
  readonly,
  toRaw,
  type InjectionKey,
} from "vue";
import type {
  DeepReadonly,
} from "vue";
import type {
  DesktopModelProjectionSnapshot,
  DesktopMotionPreviewStatus,
  DesktopMotionTuningSample,
  DesktopMotionTuningSamplesStatus,
  DesktopRuntimeCommand,
  DesktopRuntimeSnapshot,
  DesktopRuntimeSnapshotInput,
  DesktopWindowVisibilityState,
} from "../types/desktop";
import {
  defaultModelProjectionSnapshot,
  defaultSnapshot,
  normalizeModelProjectionSnapshot,
  normalizeMotionTuningSamples,
  normalizeMotionTuningSamplesStatus,
  normalizeSnapshot,
  safeNormalizeModelProjectionSnapshot,
  safeNormalizeSnapshot,
} from "./snapshot.js";
import { cloneJson } from "../utils/cloneJson.js";
import { desktopHostPort } from "./desktopHostPort.js";

const RUNTIME_CHANNEL_NAME = "ag99live.desktop.runtime";
const RUNTIME_SNAPSHOT_STORAGE_KEY = "ag99live.desktop.snapshot.v2";

type RuntimeBridgeMessage =
  | { kind: "snapshot"; snapshot: DesktopRuntimeSnapshot }
  | { kind: "snapshot_request" }
  | { kind: "snapshot_delta"; baseRevision: number; patch: Partial<DesktopRuntimeSnapshot> }
  | { kind: "model_projection"; snapshot: DesktopModelProjectionSnapshot }
  | {
    kind: "motion_tuning_samples";
    samples: DesktopMotionTuningSample[];
    status?: DesktopMotionTuningSamplesStatus;
  }
  | { kind: "motion_preview_status"; status: DesktopMotionPreviewStatus }
  | { kind: "command"; command: DesktopRuntimeCommand };

interface DesktopBridgeState {
  snapshot: DesktopRuntimeSnapshot;
  modelProjectionSnapshot: DesktopModelProjectionSnapshot;
  motionTuningSamples: DesktopMotionTuningSample[];
  motionTuningSamplesStatus: DesktopMotionTuningSamplesStatus;
  motionPreviewStatus: DesktopMotionPreviewStatus | null;
  windowState: DesktopWindowVisibilityState;
}

export interface DesktopBridgeInstance {
  state: DeepReadonly<DesktopBridgeState>;
  start: () => void;
  dispose: () => void;
  publishSnapshot: (snapshot: DesktopRuntimeSnapshotInput) => void;
  publishModelProjectionSnapshot: (snapshot: DesktopModelProjectionSnapshot) => void;
  publishMotionTuningSamples: (
    samples: unknown,
    status?: DesktopMotionTuningSamplesStatus,
  ) => void;
  publishMotionPreviewStatus: (status: DesktopMotionPreviewStatus) => void;
  sendCommand: (command: DesktopRuntimeCommand) => void;
  onCommand: (callback: (command: DesktopRuntimeCommand) => void) => () => void;
}

export const desktopBridgeKey: InjectionKey<DesktopBridgeInstance> =
  Symbol("AG99liveDesktopBridge");

const defaultWindowState: DesktopWindowVisibilityState = {
  petVisible: true,
  overlayVisible: true,
  subtitleVisible: true,
  settingsVisible: false,
};

function loadRuntimeSnapshot(): DesktopRuntimeSnapshot {
  if (typeof window === "undefined") {
    return defaultSnapshot;
  }

  const rawValue = window.localStorage.getItem(RUNTIME_SNAPSHOT_STORAGE_KEY);
  if (!rawValue) {
    return defaultSnapshot;
  }

  try {
    const nextSnapshot = safeNormalizeSnapshot(JSON.parse(rawValue), "storage");
    if (nextSnapshot) {
      return nextSnapshot;
    }
    window.localStorage.removeItem(RUNTIME_SNAPSHOT_STORAGE_KEY);
    return defaultSnapshot;
  } catch (error) {
    console.warn("[DesktopBridge] persisted snapshot rejected; using defaults.", error);
    window.localStorage.removeItem(RUNTIME_SNAPSHOT_STORAGE_KEY);
    return defaultSnapshot;
  }
}

function loadModelProjectionSnapshot(): DesktopModelProjectionSnapshot {
  return normalizeModelProjectionSnapshot(defaultModelProjectionSnapshot);
}

function persistRuntimeSnapshot(snapshot: DesktopRuntimeSnapshot): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.localStorage.setItem(RUNTIME_SNAPSHOT_STORAGE_KEY, JSON.stringify(snapshot));
  } catch (error) {
    console.warn("[DesktopBridge] Failed to persist runtime snapshot.", error);
  }
}

function reuseStableRuntimeSnapshotCollections(
  previous: DesktopRuntimeSnapshot,
  next: DesktopRuntimeSnapshot,
): DesktopRuntimeSnapshot {
  return {
    ...next,
    microphoneDevices: sameCollection(
      previous.microphoneDevices,
      next.microphoneDevices,
      (item) => `${item.deviceId}:${item.label}`,
    )
      ? previous.microphoneDevices
      : next.microphoneDevices,
    motionPlaybackRecords: sameCollection(
      previous.motionPlaybackRecords,
      next.motionPlaybackRecords,
      (item) => `${item.id}:${item.createdAt}:${item.payloadKind}:${item.playbackTurnId ?? ""}`,
    )
      ? previous.motionPlaybackRecords
      : next.motionPlaybackRecords,
  };
}

function sameCollection<T>(
  previous: readonly T[],
  next: readonly T[],
  signature: (item: T) => string,
): boolean {
  if (previous.length !== next.length) {
    return false;
  }
  for (let index = 0; index < previous.length; index += 1) {
    if (signature(previous[index]) !== signature(next[index])) {
      return false;
    }
  }
  return true;
}

export function createDesktopBridge(): DesktopBridgeInstance {
  const state = reactive<DesktopBridgeState>({
    snapshot: loadRuntimeSnapshot(),
    modelProjectionSnapshot: loadModelProjectionSnapshot(),
    motionTuningSamples: [],
    motionTuningSamplesStatus: {
      rootError: "",
      loadError: "",
      diagnostics: [],
      effectiveExamples: [],
    },
    motionPreviewStatus: null,
    windowState: defaultWindowState,
  });

  let started = false;
  let publishedSnapshot: DesktopRuntimeSnapshot | null = null;
  let publishedRecords: readonly DesktopRuntimeSnapshot["motionPlaybackRecords"][number][] | null = null;
  let publishedHistorySource: DesktopRuntimeSnapshotInput["historyEntries"] | null = null;
  let publishedHistoryLength = -1;
  let publishedHistoryLatestId: string | null = null;
  let persistTimer: ReturnType<typeof setTimeout> | undefined;
  let runtimeChannel: BroadcastChannel | null = null;
  let removeRuntimeBridgeListener: (() => void) | null = null;
  let removeStorageListener: (() => void) | null = null;
  let removeWindowStateListener: (() => void) | null = null;
  const commandListeners = new Set<(command: DesktopRuntimeCommand) => void>();

  function sendRuntimeBridgeMessage(payload: RuntimeBridgeMessage): void {
    if (desktopHostPort.getApi()) {
      desktopHostPort.getApi()!.sendRuntimeBridgeMessage(payload);
      return;
    }
    runtimeChannel?.postMessage(payload);
  }

  function start(): void {
    if (started || typeof window === "undefined") {
      return;
    }

    started = true;

    const handleRuntimeBridgeMessage = (payload: RuntimeBridgeMessage): void => {
      if (!payload || typeof payload !== "object") {
        return;
      }

      if (payload.kind === "snapshot_request") {
        if (publishedSnapshot) sendRuntimeBridgeMessage({ kind: "snapshot", snapshot: publishedSnapshot });
        return;
      }
      if (payload.kind === "snapshot" || payload.kind === "snapshot_delta") {
        const previous = toRaw(state.snapshot);
        if (payload.kind === "snapshot_delta" &&
          (payload.patch?._publisherId !== previous._publisherId || payload.baseRevision !== previous._revision)) {
          if (payload.patch?._publisherId !== previous._publisherId || (payload.patch?._revision ?? 0) > previous._revision) {
            sendRuntimeBridgeMessage({ kind: "snapshot_request" });
          }
          return;
        }
        const nextSnapshot = safeNormalizeSnapshot(
          payload.kind === "snapshot" ? payload.snapshot : { ...previous, ...payload.patch }, "broadcast", previous,
        );
        if (!nextSnapshot) {
          return;
        }
        // Revision 守卫：同一 publisher 只接受 revision 严格递增的快照
        const nextPub = nextSnapshot._publisherId;
        const currentPub = state.snapshot._publisherId;
        const nextRev = nextSnapshot._revision;
        const currentRev = state.snapshot._revision;
        if (nextPub === currentPub && nextRev <= currentRev) {
          return;
        }
        const previousLatestRecordId = state.snapshot.motionPlaybackRecords[0]?.id ?? null;
        const nextLatestRecordId = nextSnapshot.motionPlaybackRecords[0]?.id ?? null;
        if (previousLatestRecordId !== nextLatestRecordId) {
          console.info("[MotionLab] runtime snapshot received by window.", {
            windowRole: document.documentElement.dataset.windowRole ?? "unknown",
            recordCount: nextSnapshot.motionPlaybackRecords.length,
            latestRecordId: nextLatestRecordId,
            latestTurnId: nextSnapshot.motionPlaybackRecords[0]?.turnId ?? null,
            latestMessageId: nextSnapshot.motionPlaybackRecords[0]?.messageId ?? null,
          });
        }
        const stabilizedSnapshot = reuseStableRuntimeSnapshotCollections(
          toRaw(state.snapshot),
          nextSnapshot,
        );
        state.snapshot = stabilizedSnapshot;
        return;
      }

      if (payload.kind === "model_projection") {
        const nextSnapshot = safeNormalizeModelProjectionSnapshot(
          payload.snapshot,
          "broadcast",
        );
        if (!nextSnapshot) {
          return;
        }
        state.modelProjectionSnapshot = nextSnapshot;
        return;
      }

      if (payload.kind === "motion_tuning_samples") {
        state.motionTuningSamples = normalizeMotionTuningSamples(payload.samples);
        state.motionTuningSamplesStatus = normalizeMotionTuningSamplesStatus(payload.status);
        return;
      }

      if (payload.kind === "motion_preview_status") {
        state.motionPreviewStatus = cloneJson(payload.status);
        return;
      }

      if (payload.kind === "command") {
        for (const listener of commandListeners) {
          listener(payload.command);
        }
      }
    };

    if (desktopHostPort.getApi()) {
      removeRuntimeBridgeListener = desktopHostPort.getApi()!.onRuntimeBridgeMessage(
        (payload: unknown) => handleRuntimeBridgeMessage(payload as RuntimeBridgeMessage),
      );
    } else if ("BroadcastChannel" in window) {
      runtimeChannel = new BroadcastChannel(RUNTIME_CHANNEL_NAME);
      runtimeChannel.addEventListener("message", (event: MessageEvent<RuntimeBridgeMessage>) => {
        handleRuntimeBridgeMessage(event.data);
      });
    }

    sendRuntimeBridgeMessage({ kind: "snapshot_request" });
    const useRuntimeStorageFallback = !desktopHostPort.getApi() && !("BroadcastChannel" in window);
    if (useRuntimeStorageFallback) {
      const onStorage = (event: StorageEvent) => {
        if (
          useRuntimeStorageFallback
          && event.key === RUNTIME_SNAPSHOT_STORAGE_KEY
          && event.newValue
        ) {
          try {
            state.snapshot = normalizeSnapshot(
              JSON.parse(event.newValue) as DesktopRuntimeSnapshot,
            );
          } catch (error) {
            console.warn("[DesktopBridge] malformed cross-window snapshot rejected.", error);
          }
          return;
        }

      };
      window.addEventListener("storage", onStorage);
      removeStorageListener = () => {
        window.removeEventListener("storage", onStorage);
      };
    }

    const detachWindowState = desktopHostPort.getApi()?.onWindowState((nextState: DesktopWindowVisibilityState) => {
      state.windowState = nextState;
    });
    removeWindowStateListener = () => {
      detachWindowState?.();
    };
  }

  function dispose(): void {
    if (!started) {
      return;
    }

    started = false;
    clearTimeout(persistTimer);
    persistTimer = undefined;
    if (publishedSnapshot) persistRuntimeSnapshot(publishedSnapshot);
    publishedSnapshot = null;
    publishedRecords = null;
    publishedHistorySource = null;
    publishedHistoryLength = -1;
    publishedHistoryLatestId = null;
    removeStorageListener?.();
    removeStorageListener = null;
    removeWindowStateListener?.();
    removeWindowStateListener = null;
    removeRuntimeBridgeListener?.();
    removeRuntimeBridgeListener = null;
    runtimeChannel?.close();
    runtimeChannel = null;
    commandListeners.clear();
  }

  function publishSnapshot(snapshot: DesktopRuntimeSnapshotInput): void {
    const records = snapshot.motionPlaybackRecords;
    const sameRecords = publishedRecords && publishedSnapshot &&
      records.length === publishedRecords.length && records.every((record, i) => record === publishedRecords![i]);
    const latestHistoryEntry = snapshot.historyEntries[snapshot.historyEntries.length - 1];
    const sameHistory = Boolean(
      publishedSnapshot
      && snapshot.historyEntries === publishedHistorySource
      && snapshot.historyEntries.length === publishedHistoryLength
      && latestHistoryEntry?.id === publishedHistoryLatestId,
    );
    const currentSnapshot = toRaw(state.snapshot);
    const stableInput = sameHistory
      ? { ...snapshot, historyEntries: currentSnapshot.historyEntries }
      : snapshot;
    const nextSnapshot = safeNormalizeSnapshot(
      sameRecords
        ? { ...stableInput, motionPlaybackRecords: currentSnapshot.motionPlaybackRecords }
        : stableInput,
      "publish", currentSnapshot,
    );
    if (!nextSnapshot) {
      throw new Error("[DesktopBridge] publish snapshot rejected.");
    }
    const stabilizedSnapshot = reuseStableRuntimeSnapshotCollections(
      currentSnapshot,
      nextSnapshot,
    );
    const previous = currentSnapshot;
    const sendDelta = publishedSnapshot !== null && previous._publisherId === stabilizedSnapshot._publisherId;
    state.snapshot = stabilizedSnapshot;
    publishedSnapshot = stabilizedSnapshot;
    publishedRecords = records;
    publishedHistorySource = snapshot.historyEntries;
    publishedHistoryLength = snapshot.historyEntries.length;
    publishedHistoryLatestId = latestHistoryEntry?.id ?? null;
    if (!sendDelta || (!runtimeChannel && !desktopHostPort.getApi())) {
      persistRuntimeSnapshot(stabilizedSnapshot);
      sendRuntimeBridgeMessage({ kind: "snapshot", snapshot: stabilizedSnapshot });
      return;
    }
    const patch: Partial<DesktopRuntimeSnapshot> = { ...stabilizedSnapshot };
    for (const key of Object.keys(patch) as (keyof DesktopRuntimeSnapshot)[]) {
      if (key !== "_publisherId" && previous[key] === stabilizedSnapshot[key]) delete patch[key];
    }
    sendRuntimeBridgeMessage({ kind: "snapshot_delta", baseRevision: previous._revision, patch });
    if (persistTimer === undefined) {
      persistTimer = setTimeout(() => {
        persistTimer = undefined;
        if (publishedSnapshot) persistRuntimeSnapshot(publishedSnapshot);
      }, 1000);
    }
  }

  function publishModelProjectionSnapshot(
    snapshot: DesktopModelProjectionSnapshot,
  ): void {
    const nextSnapshot = safeNormalizeModelProjectionSnapshot(snapshot, "publish");
    if (!nextSnapshot) {
      throw new Error("[DesktopBridge] publish model projection snapshot rejected.");
    }
    state.modelProjectionSnapshot = nextSnapshot;
    sendRuntimeBridgeMessage({
      kind: "model_projection",
      snapshot: nextSnapshot,
    } satisfies RuntimeBridgeMessage);
  }

  function publishMotionTuningSamples(
    samples: unknown,
    status?: DesktopMotionTuningSamplesStatus,
  ): void {
    const nextSamples = normalizeMotionTuningSamples(samples);
    const nextStatus = normalizeMotionTuningSamplesStatus(status);
    state.motionTuningSamples = nextSamples;
    state.motionTuningSamplesStatus = nextStatus;
    sendRuntimeBridgeMessage({
      kind: "motion_tuning_samples",
      samples: nextSamples,
      status: nextStatus,
    } satisfies RuntimeBridgeMessage);
  }

  function publishMotionPreviewStatus(status: DesktopMotionPreviewStatus): void {
    const nextStatus = cloneJson(status);
    state.motionPreviewStatus = nextStatus;
    sendRuntimeBridgeMessage({
      kind: "motion_preview_status",
      status: nextStatus,
    } satisfies RuntimeBridgeMessage);
  }

  function sendCommand(command: DesktopRuntimeCommand): void {
    sendRuntimeBridgeMessage({
      kind: "command",
      command,
    } satisfies RuntimeBridgeMessage);
  }

  function onCommand(callback: (command: DesktopRuntimeCommand) => void): () => void {
    commandListeners.add(callback);
    return () => {
      commandListeners.delete(callback);
    };
  }

  return {
    state: readonly(state),
    start,
    dispose,
    publishSnapshot,
    publishModelProjectionSnapshot,
    publishMotionTuningSamples,
    publishMotionPreviewStatus,
    sendCommand,
    onCommand,
  };
}

export function useDesktopBridge(): DesktopBridgeInstance {
  const bridge = inject(desktopBridgeKey, null);
  if (!bridge) {
    throw new Error("[DesktopBridge] no bridge instance was provided.");
  }
  return bridge;
}
