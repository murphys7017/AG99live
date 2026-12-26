import type { ProtocolEnvelope, SystemModelSyncPayload, SystemDesktopSettingsQueryPayload, SystemDesktopSettingsSyncCompletePayload, SystemDesktopObservationRequestPayload } from "../../types/protocol.js";
import type { MotionPayloadNormalizer } from "../../types/motion.js";
import type { AdapterConnectionState } from "../state/adapterConnectionState.js";
import type { ParsedInboundEnvelope } from "./inboundProtocol.js";
import { applyDeferredMotion } from "./deferredMotionProtocol.js";
import { dispatchInboundRuntimeEvent } from "./inboundRuntimeDispatcher.js";
import { parseIncrementalOutputEvent } from "./incrementalOutputProtocol.js";
import { createIncrementalOutputRuntime } from "./incrementalOutputRuntime.js";
import { parsePreAction, type PreActionEvent } from "./preActionProtocol.js";
import { parseAmbientAction, type AmbientActionEvent } from "./ambientActionProtocol.js";
import type { PcmTimelineStream } from "../../playback-timeline/pcmTimelinePlayback.js";
import {
  mapInboundEnvelopeToEvent,
  type InboundAdapterEvent,
} from "./inboundEvents.js";
import {
  dispatchInboundEvent as dispatchInboundEventToDeps,
  type InboundDispatchDeps,
} from "./inboundDispatcher.js";
import {
  rewriteHttpUrl as rewriteHttpUrlWithActiveHost,
  rewriteModelSyncEnvelope as rewriteModelSyncEnvelopeWithActiveHost,
  rewriteSocketUrl as rewriteSocketUrlWithActiveHost,
} from "../features/modelSyncRewrite.js";
import type { useAdapterMotionTuning } from "../motion-tuning/useAdapterMotionTuning.js";
import type { ModelSyncInstance } from "../model-sync/useModelSync.js";
import type { TurnPlaybackSessionPort } from "../../turn-playback/sessionStorePort.js";
import {
  createSpeechOnlyMotionRequestBroker,
  type SpeechOnlyMotionProfileIdentity,
  type SpeechOnlyMotionRequestPayload,
} from "./speechOnlyMotionProtocol.js";
import { createMessageId } from "../core/envelope.js";
import { INBOUND_MESSAGE_TYPES } from "../core/protocolMessageTypes.js";

export interface AdapterInboundRuntimeDeps {
  onAmbientAction?: (event: AmbientActionEvent) => void;
  onBodyMotionPreview?: (envelope: ProtocolEnvelope<unknown>) => void;
  onMotionPreview?: (envelope: ProtocolEnvelope<unknown>) => void;
  onPreAction: (event: PreActionEvent) => void;
  state: AdapterConnectionState;
  getSessionStore: () => TurnPlaybackSessionPort;
  getSpeechOnlyMotionProfileIdentity: () => SpeechOnlyMotionProfileIdentity | null;
  sendSpeechOnlyMotionRequest: (
    payload: SpeechOnlyMotionRequestPayload,
    turnId: string,
    messageId: string,
  ) => boolean;
  openPcmForTimelinePlayback(turnId: string, messageId: string): Promise<PcmTimelineStream>;
  displayIncrementalText(text: string, turnId: string, messageId: string, speaking: boolean | null): void;
  recordIncrementalText(text: string, turnId: string): void;
  sendAudioCredit: Parameters<typeof createIncrementalOutputRuntime>[0]["sendAudioCredit"];
  onAsyncMessageError(error: unknown): void;
  getMotionTuningAdapter: () => ReturnType<typeof useAdapterMotionTuning> | null;
  getModelSyncAdapter: () => ModelSyncInstance | null;
  pushHistory: (role: string, text: string) => void;
  rejectMotionLabRawEvent: (eventId: string, reason: string) => void;
  stopAudioAndSettleTurn: (turnId: string | null, reason: string) => void;
  findActiveAudioSegment: () => { turnId: string | null; messageId: string } | null;
  acknowledgeMotionLabRawEventPersisted: (eventId: string) => void;
  handleDesktopObservationRequest: (envelope: ProtocolEnvelope<SystemDesktopObservationRequestPayload>) => void;
  handleDesktopPresenceRequest: (envelope: ProtocolEnvelope<import("../../types/desktopPresence.js").DesktopPresenceRequest>) => void;
  handleDesktopSettingsQuery: (envelope: ProtocolEnvelope<SystemDesktopSettingsQueryPayload>) => void;
  markDesktopSettingsSyncComplete: (
    envelope: ProtocolEnvelope<SystemDesktopSettingsSyncCompletePayload>,
  ) => void;
  setSpeechActivity: (turnId: string, active: boolean) => void;
  startMicrophoneCapture: (origin?: "manual" | "ptt" | "auto") => Promise<boolean>;
  stopMicrophoneCapture: (reason?: string) => Promise<boolean>;
  normalizeMotionPayload: MotionPayloadNormalizer;
  reportOutputSegmentRejected: (
    message: string,
    envelope: ProtocolEnvelope<unknown>,
  ) => void;
  notifyTurnLifecycle: (event: { phase: "started" | "terminal"; turnId: string }) => void;
}

export function createAdapterInboundRuntime(deps: AdapterInboundRuntimeDeps) {
  const reportedProtocolWarnings = new Set<string>();
  const speechOnlyMotion = createSpeechOnlyMotionRequestBroker({
    getProfileIdentity: deps.getSpeechOnlyMotionProfileIdentity,
    createRequestId: createMessageId,
    send: deps.sendSpeechOnlyMotionRequest,
  });
  const incremental = createIncrementalOutputRuntime({
    getStore: deps.getSessionStore,
    currentTurnId: () => deps.state.currentTurnId,
    openPcm: (turnId, messageId) => deps.openPcmForTimelinePlayback(turnId, messageId),
    displayText: (text, turnId, messageId, speaking) => deps.displayIncrementalText(text, turnId, messageId, speaking),
    recordText: (text, turnId) => deps.recordIncrementalText(text, turnId),
    sendAudioCredit: deps.sendAudioCredit,
    requestSpeechOnlyMotion: speechOnlyMotion.request,
    onAsyncError: deps.onAsyncMessageError,
  });

  function logProtocolError(
    key: string,
    message: string,
    envelope?: ProtocolEnvelope<unknown>,
  ): void {
    deps.state.lastError = message;
    deps.state.statusMessage = message;
    if (!reportedProtocolWarnings.has(key)) {
      deps.pushHistory("error", message);
      reportedProtocolWarnings.add(key);
    }
    console.warn("[Connection] protocol error.", message, envelope);
  }

  function reportRuntimeProtocolViolation(message: string): void {
    deps.state.lastError = message;
    deps.state.statusMessage = message;
    deps.pushHistory("error", message);
    console.warn("[Connection] runtime protocol violation.", message);
  }

  function tryHandlePriorityInterrupt(rawData: ParsedInboundEnvelope | ArrayBuffer | Blob): boolean {
    if (rawData instanceof ArrayBuffer || rawData instanceof Blob || deps.state.serverInfo === null) return false;
    // Full envelope and event validation still apply. Unknown/future Turns stay
    // in wire order so their turn_started cannot be overtaken by an interrupt.
    const parsed = rawData;
    if (!parsed.ok || parsed.envelope.type !== "control.interrupt") return false;
    const event = mapInboundEnvelopeToEvent(parsed.envelope);
    if (event.kind !== "interrupt" || event.turnId !== deps.state.currentTurnId) return false;
    dispatchInboundRuntimeEvent(buildDispatchDeps(), event);
    return true;
  }

  async function handleSocketMessage(rawData: ParsedInboundEnvelope | ArrayBuffer | Blob, signal?: AbortSignal): Promise<void> {
    signal?.throwIfAborted();
    if (rawData instanceof ArrayBuffer || rawData instanceof Blob) {
      if (deps.state.serverInfo === null) throw new Error("incremental_output_before_handshake");
      const buffer = rawData instanceof Blob ? await rawData.arrayBuffer() : rawData;
      signal?.throwIfAborted();
      incremental.handleAudio(buffer, signal);
      return;
    }
    const parsed = rawData;
    if (!parsed.ok) {
      if (parsed.code === "version_mismatch") {
        logProtocolError(
          parsed.warningKey ?? "version:empty",
          parsed.message,
          parsed.envelope,
        );
        return;
      }

      deps.state.lastError = parsed.message;
      deps.state.statusMessage = parsed.message;
      deps.pushHistory("error", parsed.message);
      return;
    }

    const envelope = parsed.envelope;
    if (envelope.type === "system.motion_preview") {
      if (deps.state.serverInfo !== null && envelope.turn_id === null) {
        deps.onMotionPreview?.(envelope);
      }
      return;
    }
    if (envelope.type === INBOUND_MESSAGE_TYPES.SYSTEM_BODY_MOTION_PREVIEW) {
      if (deps.state.serverInfo !== null && envelope.turn_id === null) {
        deps.onBodyMotionPreview?.(envelope);
      }
      return;
    }
    if (envelope.type === INBOUND_MESSAGE_TYPES.SYSTEM_SPEECH_ONLY_MOTION_RESULT) {
      if (deps.state.serverInfo === null) return;
      speechOnlyMotion.receive(envelope);
      return;
    }
    if (envelope.type === "output.ambient_action") {
      if (deps.state.serverInfo === null) return;
      try {
        deps.onAmbientAction?.(parseAmbientAction(envelope));
      } catch (error) {
        console.warn("[AmbientAction] optional plan rejected.", error);
      }
      return;
    }
    if (envelope.type === "output.pre_action") {
      if (deps.state.serverInfo === null) return;
      try {
        deps.onPreAction(parsePreAction(envelope));
      } catch (error) {
        console.warn("[PreAction] optional reaction rejected.", error);
      }
      return;
    }
    if (envelope.type === "output.segment_motion") {
      if (deps.state.serverInfo === null) throw new Error("deferred_motion_before_handshake");
      applyDeferredMotion(envelope, deps.getSessionStore(), deps.normalizeMotionPayload);
      return;
    }
    const streamEvent = parseIncrementalOutputEvent(envelope);
    if (streamEvent) {
      if (deps.state.serverInfo === null) throw new Error("incremental_output_before_handshake");
      incremental.handleEvent(streamEvent);
      return;
    }
    const event = mapInboundEnvelopeToEvent(envelope);
    await dispatchInboundEvent(event);
  }

  async function dispatchInboundEvent(
    event: InboundAdapterEvent,
  ): Promise<void> {
    if (
      deps.state.serverInfo === null
      && event.kind !== "server_info"
      && event.kind !== "protocol_error"
    ) {
      logProtocolError(
        "handshake:not_complete",
        `协议握手尚未完成，拒绝处理 ${event.envelope.type}。请重载 AstrBot 插件后重新连接。`,
        event.envelope,
      );
      return;
    }
    await dispatchInboundEventToDeps(buildDispatchDeps(), event);
  }

  function buildDispatchDeps(): InboundDispatchDeps {
    const sessionStore = deps.getSessionStore();
    const modelSyncAdapter = deps.getModelSyncAdapter();
    const motionTuningAdapter = deps.getMotionTuningAdapter();

    return {
      state: deps.state,
      sessionStore,
      pushHistory: deps.pushHistory,
      rejectMotionLabRawEvent: (eventId, reason) =>
        deps.rejectMotionLabRawEvent(eventId, reason),
      modelSyncAdapter: modelSyncAdapter
        ? {
            applyModelSyncMessage: (env) => modelSyncAdapter.applyModelSyncMessage(env),
          }
        : null,
      motionTuningAdapter: motionTuningAdapter
        ? { applyMotionTuningSamplesState: (env) => motionTuningAdapter.applyMotionTuningSamplesState(env) }
        : null,
      acknowledgeMotionLabRawEventPersisted: (eventId) =>
        deps.acknowledgeMotionLabRawEventPersisted(eventId),
      handleDesktopObservationRequest: (envelope) => deps.handleDesktopObservationRequest(envelope),
      handleDesktopPresenceRequest: (envelope) => deps.handleDesktopPresenceRequest(envelope),
      handleDesktopSettingsQuery: (envelope) =>
        deps.handleDesktopSettingsQuery(envelope),
      markDesktopSettingsSyncComplete: (envelope) =>
        deps.markDesktopSettingsSyncComplete(envelope),
      rewriteModelSyncEnvelope: (env) => rewriteModelSyncEnvelope(env),
      rewriteSocketUrl: (url) => rewriteSocketUrl(url),
      rewriteHttpUrl: (url) => rewriteHttpUrl(url),
      stopAudioAndSettleTurn: (turnId, reason) =>
        deps.stopAudioAndSettleTurn(turnId, reason),
      reportRuntimeProtocolViolation,
      reportOutputSegmentRejected: (message, envelope) =>
        deps.reportOutputSegmentRejected(message, envelope),
      findActiveAudioSegment: () => deps.findActiveAudioSegment(),
      normalizeMotionPayload: deps.normalizeMotionPayload,
      setSpeechActivity: deps.setSpeechActivity,
      startMicrophoneCapture: (origin) => deps.startMicrophoneCapture(origin),
      stopMicrophoneCapture: (reason) => deps.stopMicrophoneCapture(reason),
      notifyTurnLifecycle: (event) => {
        if (event.phase === "started") incremental.beginTurn(event.turnId);
        if (event.phase === "terminal") {
          incremental.cancelTurn(event.turnId);
          speechOnlyMotion.cancelTurn(event.turnId);
        }
        deps.notifyTurnLifecycle(event);
      },
      reportedProtocolWarnings,
    };
  }

  function rewriteModelSyncEnvelope(
    envelope: ProtocolEnvelope<SystemModelSyncPayload>,
  ): ProtocolEnvelope<SystemModelSyncPayload> {
    return rewriteModelSyncEnvelopeWithActiveHost(
      envelope,
      deps.state.activeWsAddress,
    );
  }

  function rewriteSocketUrl(rawUrl: string): string {
    return rewriteSocketUrlWithActiveHost(rawUrl, deps.state.activeWsAddress);
  }

  function rewriteHttpUrl(rawUrl: string | null): string {
    return rewriteHttpUrlWithActiveHost(rawUrl, deps.state.activeWsAddress);
  }

  return {
    resetIncremental: () => {
      incremental.reset();
      speechOnlyMotion.reset();
    },
    tryHandlePriorityInterrupt,
    handleSocketMessage,
    dispatchInboundEvent,
    buildDispatchDeps,
  };
}
