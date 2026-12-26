import {
  captureObservationFrame,
  DESKTOP_OBSERVATION_SCHEMA,
  sendObservationImage,
} from "./outbound/desktopObservation.js";
import { readonly } from "vue";
import type {
  DeepReadonly,
} from "vue";
import type {
  DesktopHistoryEntry,
  DesktopMotionTuningSample,
  DesktopPttHookStatus,
} from "../types/desktop";
import type {
  ProtocolEnvelope,
  SystemDesktopMediaStatePayload,
  SystemDesktopSettingsSyncCompletePayload,
  SystemDesktopRuntimeSettingsPayload,
  SystemMotionRuntimeContextPayload,
} from "../types/protocol";
import {
  clearPlaybackGroupContext as clearPlaybackGroup,
  interruptCurrentTurn as sendInterrupt,
  sendMotionLabRawEvent as sendMotionLabRawEventAction,
  sendPlaybackFinished as sendPlaybackFinishedAction,
  sendText as sendTextAction,
} from "./outbound/outboundActions.js";
import { createAdapterOutboundClient } from "./outbound/outboundClient.js";
import { createSubtitleReporter } from "./runtime/subtitleReporter.js";
import { OUTBOUND_MESSAGE_TYPES } from "./core/protocolMessageTypes.js";
import {
  createDesktopSettingsResponder,
  type DesktopRuntimeSettingsAccess,
} from "./features/desktopSettings.js";
import { useSpoutSettings } from "../spout/useSpoutSettings.js";
import { useEsp32DisplaySettings } from "../esp32-display/useEsp32DisplaySettings.js";
import {
  startEsp32DisplayConnection,
  stopEsp32DisplayConnection,
} from "../esp32-display/useEsp32DisplayConnection.js";
import { cloneConfig as cloneEsp32DisplayConfig } from "../esp32-display/types.js";
import { useAdapterMotionTuning } from "./motion-tuning/useAdapterMotionTuning.js";
import {
  createAdapterMicrophoneRuntime,
} from "./runtime/microphoneRuntime.js";
import type { PlaybackTimelineAudioControl } from "../playback-timeline/audioPlaybackControl.js";
import {
  buildConnectFailureMessage,
  buildConnectionCandidates,
  DEFAULT_ADAPTER_ADDRESS,
  normalizeWsAddress,
} from "./core/address.js";
import { openAdapterConnectionTransport } from "./core/transport.js";
import {
  buildMessageEnvelope as buildProtocolMessageEnvelope,
  createMessageId,
} from "./core/envelope.js";
import {
  loadStoredAdapterAddress,
  normalizeAdapterAddressSetting,
  savePersonaSegmentStreamEnabled,
  saveDesktopScreenshotOnSendEnabled,
  saveStoredAdapterAddress,
} from "./core/preferences.js";
import {
  loadModelViewOffsetX,
  loadModelViewOffsetY,
  loadModelViewScale,
  loadSpeechVolume,
  saveModelViewOffsetX,
  saveModelViewOffsetY,
  saveModelViewScale,
  saveSpeechVolume,
} from "../app/petPreferences.js";
import {
  createTextSegmentSink,
} from "../playback-timeline/segmentReleaseSinks.js";
import type { MotionPayloadNormalizer } from "../types/motion.js";
import type { MotionLabRawEventInput } from "../motion-lab/outboundQueue.js";
import {
  type ModelSyncInstance,
} from "./model-sync/useModelSync.js";
import type { TurnPlaybackSessionPort } from "../turn-playback/sessionStorePort.js";
import {
  resetConnectionRuntimeState as resetConnectionRuntime,
} from "./runtime/connectionRuntimeState.js";
import { createAdapterConnectionState } from "./state/adapterConnectionState.js";
import { createAdapterInboundRuntime } from "./inbound/adapterInboundRuntime.js";
import type { AmbientActionEvent } from "./inbound/ambientActionProtocol.js";
import type { AmbientActionState } from "../types/ambientAction.js";
import { SCHEMA_AMBIENT_ACTION_STATE_V1 } from "../types/protocolSchema.generated.js";
import type { PreActionEvent } from "./inbound/preActionProtocol.js";
import type {
  SpeechOnlyMotionProfileIdentity,
  SpeechOnlyMotionRequestPayload,
} from "./inbound/speechOnlyMotionProtocol.js";
import { desktopHostPort } from "../desktop-bridge/desktopHostPort.js";

type SessionStore = TurnPlaybackSessionPort;
type AdapterMotionTuning = ReturnType<typeof useAdapterMotionTuning>;

export interface AdapterTurnLifecycleEvent {
  phase: "started" | "terminal";
  turnId: string;
}

type MotionPreviewHandler = (requestId: string, motion: unknown) => string;
type BodyMotionPreviewHandler = (requestId: string, payload: unknown) => string;

export interface AdapterConnectionInstance {
  reportSegmentPresented: (turnId: string | null, messageId: string, kind: "speech" | "motion" | "text") => void;
  setPreActionObserver: (observer: ((event: PreActionEvent) => void) | null) => void;
  setAmbientActionObserver: (observer: ((event: AmbientActionEvent) => void) | null) => void;
  sendAmbientActionState: (payload: AmbientActionState) => boolean;
  sendDesktopMediaState: (payload: SystemDesktopMediaStatePayload) => boolean;
  sendMotionRuntimeContext: (payload: SystemMotionRuntimeContextPayload) => boolean;
  setMotionPreviewHandler: (handler: MotionPreviewHandler) => void;
  setBodyMotionPreviewHandler: (handler: BodyMotionPreviewHandler | null) => void;
  readonly state: DeepReadonly<ReturnType<typeof createAdapterConnectionState>>;
  readonly modelSync: ModelSyncInstance;
  initialize: () => Promise<void>;
  dispose: () => Promise<void>;
  setAddress: (nextAddress: string) => void;
  persistDesktopSetting: (key: string, value: string) => boolean;
  setDesktopScreenshotOnSendEnabled: (enabled: boolean) => void;
  setMicrophoneDevice: (deviceId: string) => void;
  setMicrophoneDevices: (devices: Parameters<ReturnType<typeof createAdapterMicrophoneRuntime>["setMicrophoneDevices"]>[0]) => void;
  refreshMicrophoneDevices: () => Promise<void>;
  connect: () => Promise<void>;
  waitUntilDesktopSettingsReady: () => Promise<void>;
  disconnect: () => Promise<void>;
  sendText: (text: string) => Promise<boolean>;
  interruptCurrentTurn: () => boolean;
  saveMotionTuningSample: (sample: DesktopMotionTuningSample) => boolean;
  deleteMotionTuningSample: (sampleId: string) => boolean;
  sendMotionLabRawEvent: (
    payload: Parameters<typeof sendMotionLabRawEventAction>[1],
    turnId?: string | null,
  ) => boolean;
  setMotionLabRawEventRecordedHandler: (
    handler: ((eventId: string) => void) | null,
  ) => void;
  setMotionLabRawEventRejectedHandler: (
    handler: ((eventId: string, reason: string) => void) | null,
  ) => void;
  setMotionLabRawEventReporter: (
    handler: ((payload: MotionLabRawEventInput, turnId: string | null) => void) | null,
  ) => void;
  setTurnLifecycleObserver: (
    observer: ((event: AdapterTurnLifecycleEvent) => void) | null,
  ) => void;
  sendPlaybackFinishedForCurrentGroup: (
    turnId: string | null,
    success: boolean,
    reason?: string,
  ) => Promise<boolean>;
  clearPlaybackGroupContext: (turnId: string | null) => void;
  toggleMicrophoneCapture: ReturnType<typeof createAdapterMicrophoneRuntime>["toggleMicrophoneCapture"];
  setPttMode: ReturnType<typeof createAdapterMicrophoneRuntime>["setPttMode"];
  setPttKeyBinding: ReturnType<typeof createAdapterMicrophoneRuntime>["setPttKeyBinding"];
  startPttCapture: ReturnType<typeof createAdapterMicrophoneRuntime>["startPttCapture"];
  stopPttCapture: ReturnType<typeof createAdapterMicrophoneRuntime>["stopPttCapture"];
  pushHistory: (role: DesktopHistoryEntry["role"], text: string) => void;
}

export interface AdapterConnectionCompositionInstance extends AdapterConnectionInstance {
  playback: AdapterPlaybackCompositionPort;
  bindPlaybackAudioControl: (control: PlaybackTimelineAudioControl) => void;
}

export interface AdapterPlaybackCompositionPort {
  releaseAssistantTextForPlayback: (
    text: string,
    messageId: string,
    turnId: string | null,
  ) => boolean;
  failAssistantTextForPlayback: (
    messageId: string,
    turnId: string | null,
    reason: string,
  ) => boolean;
  reportAudioPlaybackPreparing: () => void;
  reportAudioPlaybackStarted: (turnId: string | null, durationMs: number | null) => void;
  reportAudioPlaybackEnded: (turnId?: string | null, messageId?: string) => void;
  reportAudioPlaybackFailed: (reason: string, turnId?: string | null, messageId?: string) => void;
  reportPlaybackHistory: (text: string) => void;
}

interface CreateAdapterConnectionOptions {
  sessionStore: SessionStore;
  modelSync: ModelSyncInstance;
  normalizeMotionPayload: MotionPayloadNormalizer;
  desktopRuntimeSettings: DesktopRuntimeSettingsAccess;
}

export function createAdapterConnection(
  options: CreateAdapterConnectionOptions,
): AdapterConnectionCompositionInstance {
  const state = createAdapterConnectionState();

  let socket: WebSocket | null = null;
  let observationCaptureBusy = false;
  let presenceReadBusy = false;
  let initializePromise: Promise<void> | null = null;
  let connectAttemptSerial = 0;
  let disposed = false;
  let disposePromise: Promise<void> | null = null;
  let lifecyclePromise: Promise<void> = Promise.resolve();
  let desktopSettingsReadyPromise: Promise<void> | null = null;
  let resolveDesktopSettingsReady: (() => void) | null = null;
  const assistantHistoryKeys: string[] = [];
  const assistantHistoryKeySet = new Set<string>();

  const modelSync = options.modelSync;
  const sessionStore = options.sessionStore;
  let motionTuningAdapter: AdapterMotionTuning | null = null;
  let motionLabRawEventRecordedHandler: ((eventId: string) => void) | null = null;
  let motionLabRawEventRejectedHandler: ((eventId: string, reason: string) => void) | null = null;
  let motionLabRawEventReporter: ((
    payload: MotionLabRawEventInput,
    turnId: string | null,
  ) => void) | null = null;
  let turnLifecycleObserver: ((event: AdapterTurnLifecycleEvent) => void) | null = null;
  let preActionObserver: ((event: PreActionEvent) => void) | null = null;
  let ambientActionObserver: ((event: AmbientActionEvent) => void) | null = null;
  let motionPreviewHandler: MotionPreviewHandler | null = null;
  let bodyMotionPreviewHandler: BodyMotionPreviewHandler | null = null;
  const receivedAmbientActionIds = new Set<string>();
  let preActionInputId: string | null = null;
  const preActionReceived = new Set<string>();
  let detachPttHookStatusListener: (() => void) | null = null;
  let playbackAudioControl: PlaybackTimelineAudioControl | null = null;

  function resetDesktopSettingsReadiness(): void {
    resolveDesktopSettingsReady?.();
    state.desktopSettingsSyncReady = false;
    desktopSettingsReadyPromise = new Promise<void>((resolve) => {
      resolveDesktopSettingsReady = resolve;
    });
  }

  function markDesktopSettingsSyncComplete(
    _envelope: ProtocolEnvelope<SystemDesktopSettingsSyncCompletePayload>,
  ): void {
    state.desktopSettingsSyncReady = true;
    resolveDesktopSettingsReady?.();
    resolveDesktopSettingsReady = null;
  }

  async function waitUntilDesktopSettingsReady(): Promise<void> {
    if (!desktopSettingsReadyPromise) {
      resetDesktopSettingsReadiness();
    }
    await Promise.race([
      desktopSettingsReadyPromise,
      new Promise<never>((_, reject) => {
        window.setTimeout(
          () => reject(new Error("desktop_settings_sync_timeout")),
          25_000,
        );
      }),
    ]);
    if (!state.desktopSettingsSyncReady) {
      throw new Error("desktop_settings_sync_not_ready");
    }
  }

  function buildMessageEnvelope<TPayload>(
    type: string,
    payload: TPayload,
    turnId: string | null = null,
    messageId?: string,
  ): ProtocolEnvelope<TPayload> {
    if ((type === "input.text" || type === "input.audio_stream_start") && turnId) {
      preActionInputId = turnId;
      preActionReceived.clear();
      preActionObserver?.({ action: "input", turnId });
    }
    return buildProtocolMessageEnvelope(type, payload, turnId, messageId);
  }

  function pushHistory(role: DesktopHistoryEntry["role"], text: string): void {
    const normalizedText = text.trim();
    if (!normalizedText) {
      return;
    }

    state.historyEntries.push({
      id: createMessageId(),
      role,
      text: normalizedText,
      timestamp: new Date().toISOString(),
    });

    if (state.historyEntries.length > 80) {
      state.historyEntries.splice(0, state.historyEntries.length - 80);
    }
  }

  const microphoneRuntime = createAdapterMicrophoneRuntime({
    state,
    getSocket: () => socket,
    buildEnvelope: buildMessageEnvelope as (typeof buildMessageEnvelope),
    pushHistory: pushHistory as (role: "system" | "error", text: string) => void,
    createMessageId,
    setDesktopPttMode: (enabled, binding) => {
      if (typeof window !== "undefined") {
        desktopHostPort.getApi()?.setPttMode?.(enabled, binding ? { ...binding } : binding);
      }
    },
  });

  function applyPttHookStatus(payload: DesktopPttHookStatus): void {
    state.pttHookStatus = {
      available: Boolean(payload.available),
      enabled: Boolean(payload.enabled),
      keycode: typeof payload.keycode === "number" && Number.isFinite(payload.keycode)
        ? Math.round(payload.keycode)
        : null,
      reason: typeof payload.reason === "string" ? payload.reason : "",
      updatedAt: typeof payload.updatedAt === "string" ? payload.updatedAt : new Date().toISOString(),
    };
  }

  const {
    setMicrophoneDevice,
    setMicrophoneDevices,
    refreshMicrophoneDevices,
    toggleMicrophoneCapture,
    startMicrophoneCapture,
    stopMicrophoneCapture,
    setPttMode,
    setPttKeyBinding,
    preparePttStandby,
    startPttCapture,
    stopPttCapture,
    dispose: disposeMicrophoneRuntime,
  } = microphoneRuntime;

  function requirePlaybackAudioControl(): PlaybackTimelineAudioControl {
    if (!playbackAudioControl) {
      throw new Error("Playback audio control has not been attached to the adapter.");
    }
    return playbackAudioControl;
  }

  function bindPlaybackAudioControl(control: PlaybackTimelineAudioControl): void {
    if (playbackAudioControl) {
      throw new Error("Playback audio control may only be attached once.");
    }
    playbackAudioControl = control;
  }

  function stopAudioAndSettleTurn(turnId: string | null, reason: string): void {
    subtitleReporter.clear(turnId);
    requirePlaybackAudioControl().stopAudioAndSettleTurn(turnId, reason);
  }

  function stopAudioAndSettleAll(reason: string): void {
    requirePlaybackAudioControl().stopAudioAndSettleAll(reason);
  }

  function findActiveAudioSegment() {
    return requirePlaybackAudioControl().findActiveAudioSegment();
  }

  function findOpenAudioSegment() {
    return requirePlaybackAudioControl().findOpenAudioSegment();
  }

  // Declared before the inbound runtime: answering a desktop settings query
  // needs a way back to the adapter, and inbound handling is wired below.
  const outboundClient = createAdapterOutboundClient({
    getSocket: () => socket,
    buildEnvelope: buildMessageEnvelope as (typeof buildMessageEnvelope),
  });
  const subtitleReporter = createSubtitleReporter(outboundClient);

  function persistDesktopSetting(key: string, value: string): boolean {
    return outboundClient.send(
      OUTBOUND_MESSAGE_TYPES.SYSTEM_DESKTOP_SETTINGS_UPDATE,
      {
        update_id: `client-setting-${createMessageId()}`,
        key,
        value,
      },
    );
  }

  const { config: spoutConfig } = useSpoutSettings();
  const { config: esp32DisplayConfig } = useEsp32DisplaySettings();

  // Desktop settings requests can arrive concurrently from the web control
  // panel. Serialize the stop/apply/start sequence so an older request cannot
  // restart the connection with a stale snapshot.
  let esp32ConfigQueue: Promise<void> = Promise.resolve();

  async function applyEsp32DisplayConfig(
    nextConfig: ReturnType<typeof cloneEsp32DisplayConfig>,
  ): Promise<void> {
    const request = async (): Promise<void> => {
      const requested = cloneEsp32DisplayConfig(nextConfig);
      const currentConfig = cloneEsp32DisplayConfig(esp32DisplayConfig);
      const connectionChanged = currentConfig.host !== requested.host
        || currentConfig.port !== requested.port;
      const restartConnection = currentConfig.enabled !== requested.enabled
        || (requested.enabled && connectionChanged);

      if (!restartConnection) {
        Object.assign(esp32DisplayConfig, requested);
        return;
      }

      if (currentConfig.enabled || requested.enabled) {
        const stopped = await stopEsp32DisplayConnection();
        if (!stopped.ok) {
          throw new Error(stopped.error ?? "esp32_display_stop_failed");
        }
      }

      Object.assign(esp32DisplayConfig, { ...requested, enabled: false });
      if (!requested.enabled) return;

      // Keep this under the adapter broker's 8-second request timeout.
      const started = await startEsp32DisplayConnection(requested, 6);
      if (!started.ok) {
        // The requested values remain persisted, but the actual connection is
        // explicitly reported as disabled after a failed start.
        esp32DisplayConfig.enabled = false;
        throw new Error(started.error ?? "esp32_display_start_failed");
      }
      esp32DisplayConfig.enabled = true;
    };
    const previous = esp32ConfigQueue;
    const current = previous.then(request, request);
    esp32ConfigQueue = current.catch(() => undefined);
    return current;
  }

  const desktopSettingsResponder = createDesktopSettingsResponder(
    {
      currentAdapterAddress: () => state.address,
      applyAdapterAddress: persistAddress,
      currentDesktopScreenshotOnSendEnabled: () => state.desktopScreenshotOnSendEnabled,
      applyDesktopScreenshotOnSendEnabled: setDesktopScreenshotOnSendEnabled,
      currentPersonaSegmentStreamEnabled: () => state.personaSegmentStreamEnabled,
      applyPersonaSegmentStreamEnabled: setPersonaSegmentStreamEnabled,
      currentPttModeEnabled: () => state.pttModeEnabled,
      applyPttModeEnabled: setPttMode,
      currentPttKeyBinding: () => ({ ...state.pttKeyBinding }),
      applyPttKeyBinding: (binding) => setPttKeyBinding(binding),
      currentSpeechVolume: loadSpeechVolume,
      applySpeechVolume: saveSpeechVolume,
      currentModelViewScale: loadModelViewScale,
      applyModelViewScale: saveModelViewScale,
      currentModelViewOffsetX: loadModelViewOffsetX,
      applyModelViewOffsetX: saveModelViewOffsetX,
      currentModelViewOffsetY: loadModelViewOffsetY,
      applyModelViewOffsetY: saveModelViewOffsetY,
      runtimeSettings: options.desktopRuntimeSettings,
      currentMicrophoneDeviceId: () => state.microphoneDeviceId,
      applyMicrophoneDevice: (deviceId) => microphoneRuntime.setMicrophoneDevice(deviceId),
      currentSpoutEnabled: () => spoutConfig.enabled,
      applySpoutEnabled: (enabled) => {
        spoutConfig.enabled = enabled;
      },
      currentEsp32DisplayConfig: () => cloneEsp32DisplayConfig(esp32DisplayConfig),
      applyEsp32DisplayConfig,
    },
    (payload) => {
      outboundClient.send(
        OUTBOUND_MESSAGE_TYPES.SYSTEM_DESKTOP_SETTINGS_RESULT,
        payload,
      );
    },
  );

  const inboundRuntime = createAdapterInboundRuntime({
    onAmbientAction: (event) => {
      const actionId = event.candidate.id;
      if (receivedAmbientActionIds.has(actionId)) return;
      receivedAmbientActionIds.add(actionId);
      if (receivedAmbientActionIds.size > 256) {
        const oldestId = receivedAmbientActionIds.values().next().value;
        if (oldestId !== undefined) receivedAmbientActionIds.delete(oldestId);
      }
      ambientActionObserver?.(event);
    },
    onMotionPreview: ({ message_id, payload }) => {
      const input = payload as Record<string, unknown> | null;
      const expires = input?.expires_at_epoch_ms;
      let error = "motion_preview_payload_invalid";
      if (
        typeof expires === "number"
        && Number.isFinite(expires)
        && input?.motion
      ) {
        if (Date.now() >= expires) {
          error = "motion_preview_expired";
        } else {
          try {
            error = motionPreviewHandler?.(
              message_id,
              input.motion,
            )
              ?? "motion_preview_unavailable";
          } catch (cause) {
            console.warn("[MotionLab] desktop preview failed.", cause);
            error = "motion_preview_failed";
          }
        }
      }
      outboundClient.send(OUTBOUND_MESSAGE_TYPES.SYSTEM_MOTION_PREVIEW_RESULT, {
        request_id: message_id,
        ok: !error,
        ...(error ? { error } : {}),
      });
    },
    onBodyMotionPreview: ({ message_id, payload }) => {
      let error = "body_motion_preview_payload_invalid";
      try {
        error = bodyMotionPreviewHandler?.(message_id, payload)
          ?? "body_motion_preview_unavailable";
      } catch (cause) {
        console.warn("[ARDYMotion] desktop preview failed.", cause);
        error = "body_motion_preview_failed";
      }
      outboundClient.send(OUTBOUND_MESSAGE_TYPES.SYSTEM_BODY_MOTION_PREVIEW_RESULT, {
        request_id: message_id,
        ok: !error,
        ...(error ? { error } : {}),
      });
    },
    onPreAction: (event) => {
      if (event.action === "ready") {
        if (!preActionInputId || (event.turnId !== preActionInputId
          && !event.turnId.startsWith(`${preActionInputId}:vad:`))
          || Date.now() >= event.expiresAt || preActionReceived.has(event.requestId)) return;
        preActionReceived.add(event.requestId);
        if (preActionReceived.size > 256) preActionReceived.delete(preActionReceived.values().next().value!);
      }
      preActionObserver?.(event);
    },
    state,
    getSessionStore: () => sessionStore,
    getSpeechOnlyMotionProfileIdentity: (): SpeechOnlyMotionProfileIdentity | null => {
      const profile = options.modelSync.selectedModel.value?.semantic_axis_profile;
      if (!profile) return null;
      return {
        modelId: profile.model_id,
        profileId: profile.profile_id,
        profileRevision: profile.revision,
      };
    },
    sendSpeechOnlyMotionRequest: (
      payload: SpeechOnlyMotionRequestPayload,
      turnId: string,
      messageId: string,
    ) => outboundClient.send(
      OUTBOUND_MESSAGE_TYPES.SYSTEM_SPEECH_ONLY_MOTION_REQUEST,
      payload,
      turnId,
      messageId,
    ),
    openPcmForTimelinePlayback: (turnId, messageId) =>
      requirePlaybackAudioControl().openPcmForTimelinePlayback(turnId, messageId),
    displayIncrementalText: (text, turnId, messageId, speaking) => {
      state.lastAssistantText = text;
      state.assistantTextDeliveryTurnId = turnId;
      if (speaking !== null) subtitleReporter.show(text, turnId, messageId, speaking);
      if (speaking === false) reportSegmentPresented(turnId, messageId, "text");
    },
    recordIncrementalText: (text, turnId) => recordAssistantText(text, turnId),
    sendAudioCredit: (id, releasedBytes, releasedFrames) => {
      if (!outboundClient.send(OUTBOUND_MESSAGE_TYPES.CONTROL_AUDIO_CREDIT, {
        schema_version: "olv.audio_credit.v1", core_turn_id: id.coreTurnId,
        persona_result_id: id.personaResultId, released_bytes: releasedBytes, released_frames: releasedFrames,
      }, id.turnId)) throw new Error("incremental_audio_credit_send_failed");
    },
    onAsyncMessageError: (error) => {
      if (socket) failInboundSocket(socket, error);
    },
    getMotionTuningAdapter: () => motionTuningAdapter,
    getModelSyncAdapter: () => modelSync,
    pushHistory: pushHistory as (role: string, text: string) => void,
    rejectMotionLabRawEvent: (eventId, reason) =>
      motionLabRawEventRejectedHandler?.(eventId, reason),
    stopAudioAndSettleTurn: (turnId, reason) =>
      stopAudioAndSettleTurn(turnId, reason),
    findActiveAudioSegment: () => findActiveAudioSegment(),
    acknowledgeMotionLabRawEventPersisted: (eventId) =>
      motionLabRawEventRecordedHandler?.(eventId),
    setSpeechActivity: microphoneRuntime.setSpeechActivity,
    startMicrophoneCapture: (origin) => startMicrophoneCapture(origin),
    stopMicrophoneCapture: (reason) => stopMicrophoneCapture(reason),
    normalizeMotionPayload: options.normalizeMotionPayload,
    reportOutputSegmentRejected: (message, envelope) => {
      state.lastError = message;
      state.statusMessage = message;
      pushHistory("error", message);
      console.warn("[Connection] output segment rejected.", message, envelope);
      motionLabRawEventReporter?.({
        event_type: "motion.output_segment_rejected",
        message_id: envelope.message_id,
        source_route: "adapter_inbound",
        phase: "output_segment_rejected",
        payload_kind: "output.segment.v7",
        raw: {
          reason: message,
          type: envelope.type,
          message_id: envelope.message_id,
          turn_id: envelope.turn_id,
          payload: envelope.payload,
        },
      }, envelope.turn_id);
    },
    notifyTurnLifecycle: (event) => {
      if (event.phase === "terminal") {
        if (state.turnFinishedSuccess) subtitleReporter.end(event.turnId);
        else subtitleReporter.clear(event.turnId);
      }
      turnLifecycleObserver?.(event);
    },
    handleDesktopObservationRequest: (envelope) => {
      const connection = socket;
      const respondError = (error: string) => {
        if (socket === connection && connection?.readyState === WebSocket.OPEN) {
          outboundClient.send(OUTBOUND_MESSAGE_TYPES.SYSTEM_DESKTOP_OBSERVATION_RESULT, {
            schema_version: DESKTOP_OBSERVATION_SCHEMA,
            request_id: envelope.payload.request_id,
            ok: false,
            error,
          });
        }
      };
      if (observationCaptureBusy) {
        respondError("desktop_observation_busy");
        return;
      }
      observationCaptureBusy = true;
      void captureObservationFrame().then(async (result) => {
        if (!result.ok) {
          respondError(result.error);
          return;
        }
        if (socket !== connection || !connection || connection.readyState !== WebSocket.OPEN) return;
        const sent = await sendObservationImage(
          envelope.payload.request_id,
          result.data,
          connection,
          outboundClient.sendBinary,
        );
        if (!sent) respondError("desktop_observation_send_failed");
      }).catch(() => {
        respondError("desktop_observation_capture_failed");
      }).finally(() => { observationCaptureBusy = false; });
    },
    handleDesktopPresenceRequest: (envelope) => {
      const connection = socket;
      const read = desktopHostPort.getApi()?.readDesktopPresence;
      const respond = (result: { ok: true; snapshot: import("../types/desktopPresence.js").DesktopPresenceSnapshot }
        | { ok: false; error: string }) => {
        if (socket === connection && connection?.readyState === WebSocket.OPEN) {
          outboundClient.send(OUTBOUND_MESSAGE_TYPES.SYSTEM_DESKTOP_PRESENCE_RESULT, {
            schema_version: "ag99live.desktop_presence.v1", request_id: envelope.payload.request_id, ...result,
          });
        }
      };
      if (!read) { respond({ ok: false, error: "desktop_presence_unavailable" }); return; }
      if (presenceReadBusy) { respond({ ok: false, error: "desktop_presence_busy" }); return; }
      presenceReadBusy = true;
      void read(envelope.payload).then((snapshot) => respond({ ok: true, snapshot }))
        .catch(() => respond({ ok: false, error: "desktop_presence_read_failed" }))
        .finally(() => { presenceReadBusy = false; });
    },
    handleDesktopSettingsQuery: (envelope) => {
      void desktopSettingsResponder(envelope);
    },
    markDesktopSettingsSyncComplete,
  });

  const outboundCtx = {
    get state() {
      return state;
    },
    outboundClient,
    pushHistory: pushHistory as (role: string, text: string) => void,
    stopAudioAndSettleTurn: (turnId: string | null, reason: string) =>
      stopAudioAndSettleTurn(turnId, reason),
    findOpenAudioSegment: () => findOpenAudioSegment(),
    findOpenExecutionSegment: () => requirePlaybackAudioControl().findOpenExecutionSegment(),
    markTurnInterrupted: (turnId: string | null) => {
      if (sessionStore.getSession(turnId)) {
        sessionStore.markInterrupt(turnId);
      }
    },
    createMessageId,
  };

  function persistAddress(nextAddress: string): void {
    const normalizedAddress = normalizeAdapterAddressSetting(nextAddress);
    state.address = normalizedAddress;
    saveStoredAdapterAddress(normalizedAddress);
  }

  function setDesktopScreenshotOnSendEnabled(enabled: boolean): void {
    state.desktopScreenshotOnSendEnabled = enabled;
    saveDesktopScreenshotOnSendEnabled(enabled);
  }

  function setPersonaSegmentStreamEnabled(enabled: boolean): void {
    state.personaSegmentStreamEnabled = enabled;
    savePersonaSegmentStreamEnabled(enabled);
    if (outboundClient.canSend()) {
      syncDesktopRuntimeSettings();
    }
  }

  function syncDesktopRuntimeSettings(): void {
    const payload: SystemDesktopRuntimeSettingsPayload = {
      ...(desktopHostPort.getApi()?.readDesktopPresence
        ? { desktop_presence_schema: "ag99live.desktop_presence.v1" as const } : {}),
      ...(desktopHostPort.getApi()?.captureDesktopScreenshot
        ? { desktop_observation_schema: DESKTOP_OBSERVATION_SCHEMA } : {}),
      audio_credit_schema: "olv.audio_credit.v1",
      persona_segment_stream_enabled: state.personaSegmentStreamEnabled,
    };
    if (!outboundClient.send(OUTBOUND_MESSAGE_TYPES.SYSTEM_DESKTOP_RUNTIME_SETTINGS, payload)) {
      socket?.close();
      throw new Error("desktop_runtime_settings_sync_failed");
    }
  }

  function setAddress(nextAddress: string): void {
    persistAddress(nextAddress);
  }

  async function initialize(): Promise<void> {
    if (disposed) {
      throw new Error("Adapter connection runtime has been disposed.");
    }
    if (!initializePromise) {
      initializePromise = Promise.resolve().then(() => {
        const storedAddress = loadStoredAdapterAddress();
        if (storedAddress.trim()) {
          persistAddress(storedAddress);
        }
        void refreshMicrophoneDevices({ requestPermission: false });
        detachPttHookStatusListener?.();
        detachPttHookStatusListener = desktopHostPort.getApi()?.onPttHookStatus?.(applyPttHookStatus) ?? null;
        void desktopHostPort.getApi()?.getPttHookStatus?.().then(applyPttHookStatus).catch((error: unknown) => {
          console.warn("[AdapterConnection] failed to read PTT hook status:", error);
        });
        // 同步持久化的 PTT 模式到主进程 hook
        desktopHostPort.getApi()?.setPttMode?.(state.pttModeEnabled, { ...state.pttKeyBinding });
        if (state.pttModeEnabled) {
          void preparePttStandby();
        }
      });
    }

    await initializePromise;
  }

  function connect(): Promise<void> {
    return enqueueLifecycleOperation(async () => {
      if (disposed) {
        throw new Error("Adapter connection runtime has been disposed.");
      }
      try {
        await disconnectInternal(false);
      } catch (error) {
        projectLifecycleFailure("适配器重连清理", error);
        throw error;
      }
      if (disposed) {
        return;
      }

      let candidates: string[] = [normalizeWsAddress(DEFAULT_ADAPTER_ADDRESS)];
      try {
        candidates = buildConnectionCandidates(state.address);
      } catch (error) {
        state.status = "error";
        state.lastError = error instanceof Error ? error.message : "连接地址格式无效。";
        state.statusMessage = state.lastError;
        pushHistory("error", state.lastError);
        return;
      }

      state.status = "connecting";
      state.statusMessage = "正在连接适配器...";
      state.lastError = "";
      pushHistory("system", `开始连接 ${candidates[0]}`);

      const attemptSerial = ++connectAttemptSerial;
      resetDesktopSettingsReadiness();
      openConnectionCandidate(candidates, 0, attemptSerial);
    });
  }

  function runConnectionCleanupStep(
    step: string,
    action: () => void,
    errors: unknown[],
  ): void {
    try {
      action();
    } catch (error) {
      console.error(`[AdapterConnection] ${step} failed.`, error);
      errors.push(error);
    }
  }

  async function runConnectionCleanupStepAsync(
    step: string,
    action: () => void | Promise<unknown>,
    errors: unknown[],
  ): Promise<void> {
    try {
      await action();
    } catch (error) {
      console.error(`[AdapterConnection] ${step} failed.`, error);
      errors.push(error);
    }
  }

  function enqueueLifecycleOperation(
    operation: () => Promise<void>,
  ): Promise<void> {
    const next = lifecyclePromise.then(operation, operation);
    lifecyclePromise = next.then(
      () => undefined,
      () => undefined,
    );
    return next;
  }

  function projectLifecycleFailure(action: string, error: unknown): void {
    const details = error instanceof Error ? error.message : String(error);
    state.status = "error";
    state.lastError = `${action}失败：${details}`;
    state.statusMessage = state.lastError;
    pushHistory("error", state.lastError);
  }

  function disconnect(): Promise<void> {
    return enqueueLifecycleOperation(async () => {
      const hadActiveSocket = Boolean(socket);
      try {
        await disconnectInternal(true);
      } catch (error) {
        projectLifecycleFailure("适配器断开清理", error);
        throw error;
      }
      state.status = "disconnected";
      state.statusMessage = "已断开适配器连接。";
      if (!hadActiveSocket) {
        pushHistory("system", state.statusMessage);
      }
    });
  }

  async function disconnectInternal(markManualClose: boolean): Promise<void> {
    connectAttemptSerial += 1;
    const errors: unknown[] = [];
    runConnectionCleanupStep(
      "pending microphone start cancellation",
      () => microphoneRuntime.cancelPendingStart(),
      errors,
    );
    const reason = markManualClose ? "manual_disconnect" : "connection_reset";
    await runConnectionCleanupStepAsync(
      "runtime reset",
      () => resetConnectionRuntimeState(reason),
      errors,
    );
    if (socket) {
      const currentSocket = socket;
      socket = null;
      runConnectionCleanupStep(
        "websocket close",
        () => currentSocket.close(),
        errors,
      );
    }
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  function dispose(): Promise<void> {
    if (disposed) {
      return disposePromise ?? Promise.resolve();
    }
    disposed = true;
    disposePromise = enqueueLifecycleOperation(async () => {
      const errors: unknown[] = [];
      await runConnectionCleanupStepAsync(
        "dispose disconnect",
        () => disconnectInternal(true),
        errors,
      );
      await runConnectionCleanupStepAsync(
        "microphone runtime release",
        () => disposeMicrophoneRuntime(),
        errors,
      );
      runConnectionCleanupStep(
        "PTT hook listener detach",
        () => detachPttHookStatusListener?.(),
        errors,
      );
      detachPttHookStatusListener = null;
      if (errors.length > 0) {
        projectLifecycleFailure("适配器释放清理", errors[0]);
        throw errors[0];
      }
      state.status = "disconnected";
      state.statusMessage = "已断开适配器连接。";
      state.lastError = "";
    });
    return disposePromise;
  }

  function failInboundSocket(nextSocket: WebSocket, error: unknown): void {
    if (socket !== nextSocket) return;
    const details = error instanceof Error ? error.message : String(error);
    state.status = "error";
    state.lastError = `入站消息处理失败，连接已关闭：${details}`;
    state.statusMessage = state.lastError;
    pushHistory("error", state.lastError);
    console.error("[AdapterConnection] fatal inbound message handler error:", error);
    const cleanupErrors: unknown[] = [];
    runConnectionCleanupStep("fatal audio and timeline cleanup",
      () => stopAudioAndSettleAll("inbound_runtime_failure"), cleanupErrors);
    runConnectionCleanupStep("fatal session failure projection",
      () => failUnresolvedSessions("inbound_runtime_failure"), cleanupErrors);
    runConnectionCleanupStep("fatal websocket close", () => nextSocket.close(), cleanupErrors);
    if (cleanupErrors.length > 0) console.error("[AdapterConnection] fatal inbound cleanup completed with errors.", cleanupErrors);
  }

  function openConnectionCandidate(
    candidates: string[],
    index: number,
    attemptSerial: number,
  ): void {
    const targetAddress = candidates[index];
    state.status = "connecting";
    state.statusMessage = "正在连接适配器...";

    const transport = openAdapterConnectionTransport(targetAddress, {
      onOpen: (nextSocket) => {
        if (socket !== nextSocket || attemptSerial !== connectAttemptSerial) {
          nextSocket.close();
          return;
        }

        try {
          syncDesktopRuntimeSettings();
        } catch (error) {
          projectLifecycleFailure("桌面运行设置同步", error);
          nextSocket.close();
          return;
        }
        persistAddress(state.address);
        state.activeWsAddress = targetAddress;
        state.status = "connected";
        state.statusMessage = "连接已建立，等待后端同步。";
        state.lastError = "";
        pushHistory("system", `已连接 ${targetAddress}`);
      },
      onPriorityMessage: (nextSocket, rawData) => {
        if (socket !== nextSocket || attemptSerial !== connectAttemptSerial) return false;
        return inboundRuntime.tryHandlePriorityInterrupt(rawData);
      },
      onMessage: (nextSocket, rawData, signal) => {
        if (socket !== nextSocket || attemptSerial !== connectAttemptSerial) return;
        return inboundRuntime.handleSocketMessage(rawData, signal);
      },
      onMessageError: (nextSocket, error) => {
        if (socket !== nextSocket || attemptSerial !== connectAttemptSerial) return;
        failInboundSocket(nextSocket, error);
      },
      onError: (nextSocket, opened) => {
        if (socket !== nextSocket || attemptSerial !== connectAttemptSerial) {
          return;
        }

        state.status = "error";
        state.lastError = opened
          ? "WebSocket 连接异常，请检查地址和 AstrBot 插件状态。"
          : buildConnectFailureMessage(candidates);
        state.statusMessage = state.lastError;
        pushHistory("error", state.lastError);
      },
      onClose: (nextSocket, opened) => {
        if (socket !== nextSocket) {
          return;
        }

        socket = null;
        state.desktopSettingsSyncReady = false;
        resolveDesktopSettingsReady?.();
        resolveDesktopSettingsReady = null;
        void enqueueLifecycleOperation(async () => {
          let cleanupError: unknown = null;
          try {
            await resetConnectionRuntimeState("connection_closed");
          } catch (error) {
            cleanupError = error;
          }

          if (cleanupError !== null) {
            projectLifecycleFailure("连接关闭清理", cleanupError);
          }

          if (!opened) {
            if (state.status !== "error") {
              state.status = "error";
              state.lastError = buildConnectFailureMessage(candidates);
              state.statusMessage = state.lastError;
              pushHistory("error", state.lastError);
            }
            return;
          }

          if (state.status !== "error") {
            state.status = "disconnected";
            state.statusMessage = "连接已关闭。";
            pushHistory("system", state.statusMessage);
          }
        }).catch((error) => {
          projectLifecycleFailure("连接关闭清理", error);
        });
      },
    });
    socket = transport.socket;
  }

  async function resetConnectionRuntimeState(reason: string): Promise<void> {
    subtitleReporter.clear();
    preActionInputId = null;
    preActionReceived.clear();
    preActionObserver?.({ action: "cancel", turnId: null });
    inboundRuntime.resetIncremental();
    const errors: unknown[] = [];
    runConnectionCleanupStep(
      "unresolved session failure projection",
      () => failUnresolvedSessions(reason),
      errors,
    );
    await runConnectionCleanupStepAsync(
      "connection runtime state reset",
      () => resetConnectionRuntime({
        state,
        stopMicrophoneCapture,
        stopAudioAndSettleAll,
        modelSyncAdapter: modelSync,
      }, reason),
      errors,
    );
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  function failUnresolvedSessions(reason: string): void {
    const errors: unknown[] = [];
    for (const session of sessionStore.getSessions()) {
      if (session.phase !== "completed" && session.phase !== "failed") {
        runConnectionCleanupStep(
          `session failure (${session.turnId})`,
          () => sessionStore.markSessionFailed(session.turnId, reason),
          errors,
        );
      }
    }
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  function recordAssistantText(text: string, turnId: string | null): void {
    if (!turnId) {
      pushHistory("assistant", text);
      return;
    }

    const dedupeKey = `${turnId.length}:${turnId}:${text}`;
    if (assistantHistoryKeySet.has(dedupeKey)) {
      return;
    }

    assistantHistoryKeySet.add(dedupeKey);
    assistantHistoryKeys.push(dedupeKey);
    if (assistantHistoryKeys.length > 120) {
      const expiredKey = assistantHistoryKeys.shift();
      if (expiredKey) {
        assistantHistoryKeySet.delete(expiredKey);
      }
    }

    pushHistory("assistant", text);
  }

  function updateAssistantText(text: string, turnId: string | null): void {
    state.lastAssistantText = text;
    recordAssistantText(text, turnId);
  }

  const textSegmentSink = createTextSegmentSink({
    state,
    updateAssistantText,
    markTextDelivered: (turnId, messageId) => {
      sessionStore.markTextDelivered(turnId, messageId);
    },
    markTextFailed: (turnId, messageId, reason) => {
      sessionStore.markTextFailed(turnId, messageId, reason);
    },
  });

  function releaseAssistantTextForPlayback(
    text: string,
    messageId: string,
    turnId: string | null,
  ): boolean {
    const accepted = textSegmentSink.releaseAssistantTextForPlayback(
      text,
      messageId,
      turnId,
    );
    if (accepted) {
      subtitleReporter.show(text, turnId, messageId);
      if (turnId && sessionStore.getSession(turnId)?.segments.get(messageId)?.audio.terminal === "absent") reportSegmentPresented(turnId, messageId, "text");
    }
    return accepted;
  }

  function failAssistantTextForPlayback(
    messageId: string,
    turnId: string | null,
    reason: string,
  ): boolean {
    return textSegmentSink.failAssistantTextForPlayback(
      messageId,
      turnId,
      reason,
    );
  }

  function sendText(text: string): Promise<boolean> {
    return sendTextAction(outboundCtx, text);
  }

  let presentedTurnId: string | null = null;
  const presentedResources = new Set<string>();
  function reportSegmentPresented(turnId: string | null, messageId: string, kind: "speech" | "motion" | "text"): void {
    if (turnId && turnId === state.currentTurnId && messageId) {
      if (presentedTurnId !== turnId) {
        presentedResources.clear();
        presentedTurnId = turnId;
      }
      const key = `${kind}:${messageId}`;
      if (!presentedResources.has(key) && outboundClient.send("system.segment_presented", { segment_id: messageId, kind }, turnId)) {
        presentedResources.add(key);
      }
    }
  }

  function setTurnLifecycleObserver(
    observer: ((event: AdapterTurnLifecycleEvent) => void) | null,
  ): void {
    turnLifecycleObserver = observer;
  }

  function interruptCurrentTurn(): boolean {
    const pendingInputId = preActionInputId;
    const continuousCapture = state.micCapturing && !state.pttModeEnabled;
    preActionInputId = continuousCapture ? pendingInputId : null;
    preActionObserver?.({ action: "cancel", turnId: continuousCapture ? state.currentTurnId : null });
    const inputInterrupted = !continuousCapture && pendingInputId && pendingInputId !== state.currentTurnId
      ? outboundClient.send(OUTBOUND_MESSAGE_TYPES.CONTROL_INTERRUPT, {}, pendingInputId)
      : false;
    return sendInterrupt(outboundCtx) || Boolean(inputInterrupted);
  }

  function saveMotionTuningSample(sample: DesktopMotionTuningSample): boolean {
    return motionTuningAdapter?.saveMotionTuningSample(sample) ?? false;
  }

  function deleteMotionTuningSample(sampleId: string): boolean {
    return motionTuningAdapter?.deleteMotionTuningSample(sampleId) ?? false;
  }

  function sendMotionLabRawEvent(
    payload: Parameters<typeof sendMotionLabRawEventAction>[1],
    turnId?: string | null,
  ): boolean {
    if (socket && socket.bufferedAmount > 128 * 1024) return false;
    return sendMotionLabRawEventAction(outboundCtx, payload, turnId);
  }


  function setMotionLabRawEventRecordedHandler(
    handler: ((eventId: string) => void) | null,
  ): void {
    motionLabRawEventRecordedHandler = handler;
  }

  function setMotionLabRawEventRejectedHandler(
    handler: ((eventId: string, reason: string) => void) | null,
  ): void {
    motionLabRawEventRejectedHandler = handler;
  }

  function setMotionLabRawEventReporter(
    handler: ((payload: MotionLabRawEventInput, turnId: string | null) => void) | null,
  ): void {
    motionLabRawEventReporter = handler;
  }

  async function sendPlaybackFinished(
    turnId: string | null,
    success: boolean,
    reason?: string,
  ): Promise<boolean> {
    return sendPlaybackFinishedAction(outboundCtx, turnId, success, reason);
  }

  function clearPlaybackGroupContext(
    turnId: string | null,
  ): void {
    clearPlaybackGroup(outboundCtx, turnId);
  }

  motionTuningAdapter = useAdapterMotionTuning(
    state,
    {
      getSocket: () => socket,
      buildMessageEnvelope,
      pushHistory,
      setLastError: (message: string) => {
        state.lastError = message;
        state.statusMessage = message;
      },
      setStatusMessage: (message: string) => {
        state.statusMessage = message;
      },
    },
  );

  return {
    state: readonly(state),
    modelSync,
    initialize,
    dispose,
    setAddress,
    persistDesktopSetting,
    setDesktopScreenshotOnSendEnabled,
    setMicrophoneDevice,
    setMicrophoneDevices,
    refreshMicrophoneDevices,
    connect,
    waitUntilDesktopSettingsReady,
    disconnect,
    sendText,
    reportSegmentPresented,
    setTurnLifecycleObserver,
    setPreActionObserver: (observer: ((event: PreActionEvent) => void) | null) => {
      preActionObserver = observer;
    },
    setAmbientActionObserver: (observer) => {
      ambientActionObserver = observer;
    },
    sendAmbientActionState: (payload) => outboundClient.send(
      OUTBOUND_MESSAGE_TYPES.SYSTEM_AMBIENT_ACTION_STATE,
      { ...payload, schema_version: SCHEMA_AMBIENT_ACTION_STATE_V1 },
      null,
      payload.kind === "lifecycle" ? payload.action_id : undefined,
    ),
    sendDesktopMediaState: (payload) => outboundClient.send(
      OUTBOUND_MESSAGE_TYPES.SYSTEM_DESKTOP_MEDIA_STATE,
      payload,
    ),
    sendMotionRuntimeContext: (payload) => outboundClient.send(
      OUTBOUND_MESSAGE_TYPES.SYSTEM_MOTION_RUNTIME_CONTEXT,
      payload,
    ),
    setMotionPreviewHandler: (handler) => {
      motionPreviewHandler = handler;
    },
    setBodyMotionPreviewHandler: (handler) => {
      bodyMotionPreviewHandler = handler;
    },
    interruptCurrentTurn,
    saveMotionTuningSample,
    deleteMotionTuningSample,
    sendMotionLabRawEvent,
    setMotionLabRawEventRecordedHandler,
    setMotionLabRawEventRejectedHandler,
    setMotionLabRawEventReporter,
    sendPlaybackFinishedForCurrentGroup: sendPlaybackFinished,
    clearPlaybackGroupContext,
    toggleMicrophoneCapture,
    setPttMode,
    setPttKeyBinding,
    startPttCapture,
    stopPttCapture,
    pushHistory,
    playback: {
      releaseAssistantTextForPlayback,
      failAssistantTextForPlayback,
      reportAudioPlaybackPreparing: () => {
        state.isPlayingAudio = false;
        state.statusMessage = "收到语音回复，正在准备播放。";
        pushHistory("system", state.statusMessage);
      },
      reportAudioPlaybackStarted: (turnId, durationMs) => {
        state.isPlayingAudio = true;
        state.statusMessage = "收到语音回复，正在播放。";
        const latencyEvent = {
          type: "audio_playback_started" as const,
          turnId,
          durationMs,
          startedAtMonotonicMs: performance.now(),
          timestampEpochMs: Date.now(),
        };
        console.info("[Connection] audio playback started.", latencyEvent);
        desktopHostPort.getApi()?.reportLatencyEvent?.(latencyEvent);
      },
      reportAudioPlaybackEnded: (turnId, messageId) => {
        state.isPlayingAudio = false;
        subtitleReporter.end(turnId, messageId);
      },
      reportAudioPlaybackFailed: (reason, turnId, messageId) => {
        subtitleReporter.clear(turnId, messageId);
        state.isPlayingAudio = false;
        state.lastError = reason === "audio_autoplay_blocked"
          ? "浏览器拒绝自动播放语音。"
          : "音频播放失败。";
        state.statusMessage = "语音播放失败，已回传结束状态。";
        pushHistory("error", state.lastError);
      },
      reportPlaybackHistory: (text) => {
        pushHistory("system", text);
      },
    },
    bindPlaybackAudioControl,
  };
}
