import { watch, type ComputedRef, type Ref } from "vue";
import type { ModelEngineSettings } from "../model-engine/settings";
import {
  type Live2dPresentationSettings,
} from "../live2d-renderer/settings";
import type {
  DesktopAssistantFeedbackState,
  DesktopHistoryEntry,
  DesktopMicrophoneDevice,
  DesktopModelProjectionSnapshot,
  DesktopMotionPlaybackRecord,
  DesktopPttKeyBinding,
  DesktopPttHookStatus,
  DesktopRuntimeSnapshotInput,
  DesktopMotionTuningSamplesStatus,
} from "../types/desktop";
import type { ModelSummary, SystemServerInfoPayload } from "../types/protocol";
import type { SemanticAxisProfile } from "../types/semantic-axis-profile";
import type { ModelSyncInstance } from "../adapter-connection/model-sync/useModelSync";
import {
  buildAdapterRuntimeProjection,
  buildDesktopRuntimeSnapshot,
} from "./projection.js";
import {
  nextSnapshotRevision,
  getPublisherId,
} from "./snapshot/runtimeSnapshot.js";
import { cloneJson } from "../utils/cloneJson.js";

const SNAPSHOT_DEBOUNCE_MS = 60;

interface PetRuntimeSnapshotAdapterPort {
  readonly state: {
    readonly address: string;
    readonly desktopScreenshotOnSendEnabled: boolean;
    readonly microphoneDeviceId: string;
    readonly microphoneDevices: readonly DesktopMicrophoneDevice[];
    readonly statusMessage: string;
    readonly serverInfo: SystemServerInfoPayload | null;
    readonly lastAssistantText: string;
    readonly lastTranscription: string;
    readonly lastImageCount: number;
    readonly currentTurnId: string | null;
    readonly micCapturing: boolean;
    readonly microphoneStandby: boolean;
    readonly isPlayingAudio: boolean;
    readonly pttModeEnabled: boolean;
    readonly pttKeyBinding: DesktopPttKeyBinding;
    readonly pttHookStatus: DesktopPttHookStatus;
    readonly historyEntries: readonly DesktopHistoryEntry[];
    readonly motionTuningSamples: readonly unknown[];
    readonly motionTuningSamplesStatus: DesktopMotionTuningSamplesStatus;
  };
}

interface PetRuntimeSnapshotBridgePort {
  publishSnapshot: (snapshot: DesktopRuntimeSnapshotInput) => void;
  publishMotionTuningSamples: (
    samples: unknown,
    status: DesktopMotionTuningSamplesStatus,
  ) => void;
  publishModelProjectionSnapshot: (snapshot: DesktopModelProjectionSnapshot) => void;
}

interface PetRuntimeSnapshotPublisherOptions {
  adapter: PetRuntimeSnapshotAdapterPort;
  bridge: PetRuntimeSnapshotBridgePort;
  modelSyncState: ModelSyncInstance["state"];
  selectedModel: Ref<ModelSummary | null>;
  selectedSemanticAxisProfile: Ref<SemanticAxisProfile | null>;
  motionEngineSettings: ModelEngineSettings;
  live2dPresentationSettings: Live2dPresentationSettings;
  motionPlaybackRecords: { readonly value: readonly DesktopMotionPlaybackRecord[] };
  connectionState: ComputedRef<string>;
  connectionLabel: ComputedRef<string>;
  stageMessage: ComputedRef<string>;
  aiState: ComputedRef<string>;
  manualPreviewText: Ref<string>;
  latestAssistantFeedback: ComputedRef<DesktopAssistantFeedbackState>;
}

function createDebounce(): {
  schedule(fn: () => void): void;
  flush(): void;
  cancel(): void;
} {
  let timerId = 0;
  let pending: (() => void) | null = null;

  function schedule(fn: () => void): void {
    pending = fn;
    if (timerId) {
      return;
    }
    timerId = window.setTimeout(() => {
      timerId = 0;
      const task = pending;
      pending = null;
      task?.();
    }, SNAPSHOT_DEBOUNCE_MS);
  }

  function flush(): void {
    if (timerId) {
      window.clearTimeout(timerId);
      timerId = 0;
    }
    const task = pending;
    pending = null;
    task?.();
  }

  function cancel(): void {
    pending = null;
    if (timerId) {
      window.clearTimeout(timerId);
      timerId = 0;
    }
  }

  return { schedule, flush, cancel };
}

export interface PetRuntimeSnapshotPublisher {
  publishRuntimeSnapshot: () => void;
  publishMotionTuningSamples: () => void;
  publishModelProjectionSnapshot: () => void;
  dispose: () => void;
}

export function createPetRuntimeSnapshotPublisher(
  options: PetRuntimeSnapshotPublisherOptions,
): PetRuntimeSnapshotPublisher {
  const snapshotDebounce = createDebounce();
  const motionTuningDebounce = createDebounce();
  const modelProjectionDebounce = createDebounce();
  let lastPublishedMotionRecordId: string | null = null;
  function buildRuntimeSnapshotInput() {
    const a = options.adapter.state;
    const adapterProjection = buildAdapterRuntimeProjection({
      address: a.address,
      desktopScreenshotOnSendEnabled: a.desktopScreenshotOnSendEnabled,
      microphoneDeviceId: a.microphoneDeviceId,
      microphoneDevices: a.microphoneDevices,
      statusMessage: a.statusMessage,
      serverWsUrl: a.serverInfo?.ws_url ?? "",
      httpBaseUrl: a.serverInfo?.http_base_url ?? "",
      lastAssistantText: a.lastAssistantText,
      lastTranscription: a.lastTranscription,
      lastImageCount: a.lastImageCount,
      currentTurnId: a.currentTurnId,
      micCapturing: a.micCapturing,
      microphoneStandby: a.microphoneStandby,
      isPlayingAudio: a.isPlayingAudio,
      pttModeEnabled: a.pttModeEnabled,
      pttKeyBinding: a.pttKeyBinding,
      pttHookStatus: a.pttHookStatus,
      historyEntries: a.historyEntries,
    });

    return {
      adapter: adapterProjection,
      motionEngineSettings: options.motionEngineSettings,
      live2dPresentationSettings: options.live2dPresentationSettings,
      motionPlaybackRecords: options.motionPlaybackRecords.value,
      connectionState: options.connectionState.value,
      connectionLabel: options.connectionLabel.value,
      stageMessage: options.stageMessage.value,
      aiState: options.aiState.value,
      lastUpdated: options.modelSyncState.lastUpdated,
      manualPreviewText: options.manualPreviewText.value,
      latestAssistantFeedback: options.latestAssistantFeedback.value,
    };
  }

  function publishSnapshotWithRevision(input: ReturnType<typeof buildRuntimeSnapshotInput>): void {
    const snap = buildDesktopRuntimeSnapshot(input);
    const latestMotionRecord = snap.motionPlaybackRecords[0] ?? null;
    if (latestMotionRecord?.id !== lastPublishedMotionRecordId) {
      console.info("[MotionLab] runtime snapshot motion history updated.", {
        recordCount: snap.motionPlaybackRecords.length,
        latestRecordId: latestMotionRecord?.id ?? null,
        latestTurnId: latestMotionRecord?.turnId ?? null,
        latestMessageId: latestMotionRecord?.messageId ?? null,
      });
      lastPublishedMotionRecordId = latestMotionRecord?.id ?? null;
    }
    options.bridge.publishSnapshot({
      ...snap,
      _publisherId: getPublisherId(),
      _revision: nextSnapshotRevision(),
    });
  }

  function scheduleRuntimeSnapshotPublish(): void {
    snapshotDebounce.schedule(() => {
      publishSnapshotWithRevision(buildRuntimeSnapshotInput());
    });
  }

  const runtimeSnapshotWatchSource = () => {
    const a = options.adapter.state;
    // History entries are append-only; tracking the tail avoids traversing old entries per text chunk.
    const latestHistoryEntry = a.historyEntries[a.historyEntries.length - 1];
    const feedback = options.latestAssistantFeedback.value;
    return [
      a.address,
      a.desktopScreenshotOnSendEnabled,
      a.microphoneDeviceId,
      a.microphoneDevices,
      a.statusMessage,
      a.serverInfo?.ws_url,
      a.serverInfo?.http_base_url,
      a.lastAssistantText,
      a.lastTranscription,
      a.lastImageCount,
      a.currentTurnId,
      a.micCapturing,
      a.microphoneStandby,
      a.isPlayingAudio,
      a.pttModeEnabled,
      a.pttKeyBinding.code,
      a.pttKeyBinding.label,
      a.pttKeyBinding.uiohookKeycode,
      a.pttHookStatus.available,
      a.pttHookStatus.enabled,
      a.pttHookStatus.keycode,
      a.pttHookStatus.reason,
      a.pttHookStatus.updatedAt,
      a.historyEntries.length,
      latestHistoryEntry?.id,
      latestHistoryEntry?.role,
      latestHistoryEntry?.timestamp,
      latestHistoryEntry?.text,
      options.motionEngineSettings.motionIntensityScale,
      options.live2dPresentationSettings.ambientMotionEnabled,
      options.live2dPresentationSettings.physicsResponseScale,
      options.live2dPresentationSettings.renderDprCap,
      options.motionPlaybackRecords.value,
      options.connectionState.value,
      options.connectionLabel.value,
      options.stageMessage.value,
      options.aiState.value,
      options.modelSyncState.lastUpdated,
      options.manualPreviewText.value,
      feedback.available,
      feedback.approved,
    ];
  };

  const stopRuntimeSnapshotWatch = watch(
    runtimeSnapshotWatchSource,
    scheduleRuntimeSnapshotPublish,
    { immediate: true },
  );

  function publishRuntimeSnapshot(): void {
    snapshotDebounce.cancel();
    publishSnapshotWithRevision(buildRuntimeSnapshotInput());
  }

  function publishMotionTuningSamples(): void {
    options.bridge.publishMotionTuningSamples(
      options.adapter.state.motionTuningSamples.map((sample) => cloneJson(sample)),
      cloneJson(options.adapter.state.motionTuningSamplesStatus) as DesktopMotionTuningSamplesStatus,
    );
  }

  // ── Runtime snapshot ────────────────────────────────────────────
  // Build adapter + session projections from source state,
  // then assemble the final snapshot.

  // ── Motion tuning projection ────────────────────────────────────

  const stopMotionTuningWatch = watch(
    () => ({
      samples: options.adapter.state.motionTuningSamples,
      status: options.adapter.state.motionTuningSamplesStatus,
    }),
    () => {
      motionTuningDebounce.schedule(() => {
        publishMotionTuningSamples();
      });
    },
    { deep: true, immediate: true },
  );

  // ── Model projection snapshot ────────────────────────────────────

  function buildModelProjectionSnapshot(): DesktopModelProjectionSnapshot {
    const model = options.selectedModel.value;
    return {
      selectedModelName: model?.name ?? "",
      selectedModelIconUrl: model?.icon_url ?? "",
      lastUpdated: options.modelSyncState.lastUpdated,
      runtimeSemanticAxisProfile: options.selectedSemanticAxisProfile.value
        ? cloneJson(options.selectedSemanticAxisProfile.value)
        : null,
      motionTuningEffectiveExamples: options.adapter.state.motionTuningSamplesStatus.effectiveExamples
        .map((example) => cloneJson(example)),
    };
  }

  function publishModelProjectionSnapshot(): void {
    modelProjectionDebounce.cancel();
    options.bridge.publishModelProjectionSnapshot(buildModelProjectionSnapshot());
  }

  const stopModelProjectionWatch = watch(
    () => [
      options.modelSyncState.lastUpdated,
      options.selectedModel.value?.name ?? "",
      options.selectedModel.value?.icon_url ?? "",
      options.selectedSemanticAxisProfile.value,
      options.adapter.state.motionTuningSamplesStatus.effectiveExamples,
    ],
    () => {
      modelProjectionDebounce.schedule(() => {
        options.bridge.publishModelProjectionSnapshot(buildModelProjectionSnapshot());
      });
    },
    { deep: true, immediate: true },
  );

  function dispose(): void {
    stopRuntimeSnapshotWatch();
    stopMotionTuningWatch();
    stopModelProjectionWatch();
    snapshotDebounce.flush();
    motionTuningDebounce.flush();
    modelProjectionDebounce.flush();
  }

  return {
    publishRuntimeSnapshot,
    publishMotionTuningSamples,
    publishModelProjectionSnapshot,
    dispose,
  };
}
