import type {
  OutputTranscriptionPayload,
  OutputAudioFeaturesPayload,
  ProtocolEnvelope,
} from "../../types/protocol.js";
import type {
  MotionPayloadNormalizer,
  OutputSegmentMotionExecutionPayload,
} from "../../types/motion.js";
import type {
  OutputSegmentCommitResult,
  OutputSegmentMaterial,
} from "../../turn-playback/session.js";
import type { InboundAdapterEvent } from "./inboundEvents.js";
import { resolvePresentSegmentMotionSlot } from "./inboundPayloads.js";

export interface InboundOutputDispatchState {
  statusMessage: string;
  lastError: string;
  lastTranscription: string;
  lastImageCount: number;
}

export interface InboundOutputDispatchDeps {
  state: InboundOutputDispatchState;
  sessionStore: {
    commitOutputSegment: (
      turnId: string | null,
      messageId: string,
      material: OutputSegmentMaterial,
      sequence: number,
    ) => OutputSegmentCommitResult;
    appendAudioFeatures: (
      turnId: string,
      messageId: string,
      payload: OutputAudioFeaturesPayload,
    ) => void;
  };
  pushHistory: (role: string, text: string) => void;
  rewriteHttpUrl: (rawUrl: string | null) => string;
  normalizeMotionPayload: MotionPayloadNormalizer;
  reportOutputSegmentRejected: (
    message: string,
    envelope: ProtocolEnvelope<unknown>,
  ) => void;
}

type InboundOutputEvent = Extract<
  InboundAdapterEvent,
  | { kind: "output_segment" }
  | { kind: "output_audio_features" }
  | { kind: "output_transcription" }
>;

export async function dispatchInboundOutputEvent(
  deps: InboundOutputDispatchDeps,
  event: InboundOutputEvent,
): Promise<void> {
  if (event.kind === "output_transcription") {
    applyOutputTranscription(deps, event.envelope);
    return;
  }
  if (event.kind === "output_audio_features") {
    deps.sessionStore.appendAudioFeatures(
      event.turnId,
      event.messageId,
      event.payload,
    );
    return;
  }
  applyOutputSegment(deps, event);
}

function applyOutputSegment(
  deps: InboundOutputDispatchDeps,
  event: Extract<InboundAdapterEvent, { kind: "output_segment" }>,
): void {
  const { payload } = event;
  const { state } = deps;
  console.info("[InboundOutputDispatcher] output segment received.", {
    turnId: event.turnId,
    messageId: event.messageId,
    sequence: payload.sequence,
    textState: payload.text.state,
    audioState: payload.audio.state,
    motionState: payload.motion.state,
    motionSchema: payload.motion.state === "present"
      && payload.motion.payload
      && typeof payload.motion.payload === "object"
      ? String((payload.motion.payload as Record<string, unknown>).schema_version ?? "")
      : "",
    imageCount: payload.images.length,
    speechCueCount: payload.speech.state === "present" ? payload.speech.cues.length : 0,
  });
  let normalizedMotion: OutputSegmentMotionExecutionPayload | null = null;
  let rejectionReason: string | null = null;
  if (payload.motion.state === "present") {
    const resolved = resolvePresentSegmentMotionSlot(
      event.envelope.type,
      payload.motion,
      deps.normalizeMotionPayload,
    );
    if (!resolved.ok) {
      rejectionReason = `output_segment_motion_invalid:${event.messageId}:${resolved.error.message}`;
      console.warn("[InboundOutputDispatcher] motion payload normalization failed.", {
        turnId: event.turnId,
        messageId: event.messageId,
        reason: resolved.error.message,
      });
    } else {
      normalizedMotion = resolved.payload.payload;
      console.info("[InboundOutputDispatcher] motion payload normalized.", {
        turnId: event.turnId,
        messageId: event.messageId,
        kind: normalizedMotion.kind,
      });
    }
  }

  const resolvedAudioUrl = rejectionReason === null && payload.audio.state === "present"
    ? deps.rewriteHttpUrl(payload.audio.url)
    : null;
  if (
    rejectionReason === null
    && payload.audio.state === "present"
    && (!resolvedAudioUrl || !resolvedAudioUrl.trim())
  ) {
    rejectionReason = `output_segment_audio_url_invalid:${event.messageId}`;
  }

  const material: OutputSegmentMaterial = rejectionReason !== null
    ? { state: "rejected", reason: rejectionReason }
    : {
        state: "accepted",
        text: payload.text,
        audio: payload.audio.state === "present"
          ? {
              state: "present",
              url: resolvedAudioUrl!,
            }
          : payload.audio,
        motion: payload.motion.state === "present"
          ? {
              state: "present",
              payload: normalizedMotion as OutputSegmentMotionExecutionPayload,
              source: payload.motion.source,
            }
          : payload.motion,
        speech: payload.speech,
      };

  // SessionStore is the sole owner of the complete segment material.
  const commitResult = deps.sessionStore.commitOutputSegment(
    event.turnId,
    event.messageId,
    material,
    payload.sequence,
  );
  if (commitResult.status === "rejected") {
    console.error("[InboundOutputDispatcher] output segment commit rejected.", {
      turnId: event.turnId,
      messageId: event.messageId,
      reason: commitResult.reason,
    });
    deps.reportOutputSegmentRejected(commitResult.reason, event.envelope);
    return;
  }
  if (material.state === "rejected") {
    console.error("[InboundOutputDispatcher] output segment rejected before playback.", {
      turnId: event.turnId,
      messageId: event.messageId,
      reason: material.reason,
    });
    deps.reportOutputSegmentRejected(material.reason, event.envelope);
    return;
  }

  state.lastImageCount = payload.images.length;
  const failures = [
    payload.text.state === "failed" ? `text:${payload.text.reason}` : "",
    payload.audio.state === "failed" ? `audio:${payload.audio.reason}` : "",
    payload.motion.state === "failed" ? `motion:${payload.motion.reason}` : "",
  ].filter(Boolean);
  state.lastError = failures.join("; ");
  state.statusMessage = failures.length > 0
    ? "已收到完整回复，但部分播放材料失败。"
    : "已收到完整回复，准备统一播放。";
  console.info("[InboundOutputDispatcher] output segment committed for playback.", {
    turnId: event.turnId,
    messageId: event.messageId,
    motionPayloadPresent: normalizedMotion !== null,
    audioUrlPresent: payload.audio.state === "present",
    textLength: payload.text.state === "present" ? payload.text.content.length : 0,
    imageCount: payload.images.length,
    failures,
  });
}

function applyOutputTranscription(
  deps: InboundOutputDispatchDeps,
  envelope: ProtocolEnvelope<OutputTranscriptionPayload>,
): void {
  const text = envelope.payload.text.trim();
  if (!text) {
    return;
  }
  console.info("[InboundOutputDispatcher] transcription received.", {
    turnId: envelope.turn_id,
    textLength: text.length,
    receivedAtMonotonicMs: performance.now(),
    timestampEpochMs: Date.now(),
  });
  deps.state.lastTranscription = text;
  const stage = envelope.payload.stage ?? "final";
  if (stage === "streaming") {
    deps.state.statusMessage = "正在实时识别。";
    return;
  }
  deps.state.statusMessage = stage === "review"
    ? "任务输入已完成语音复核。"
    : "已收到语音转写。";
  if (stage === "final") {
    deps.pushHistory("transcription", text);
  }
}
