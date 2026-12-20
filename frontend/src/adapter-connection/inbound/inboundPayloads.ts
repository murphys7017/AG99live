import { isDesktopPresenceRequest } from "../../types/desktopPresence.js";
import type {
  ControlErrorPayload,
  ControlTurnFinishedPayload,
  OutputSegmentPayload,
  OutputAudioFeatureFrame,
  OutputAudioFeaturesPayload,
  OutputExecutionPayload,
  OutputTranscriptionPayload,
  ProtocolEnvelope,
  SystemMotionTuningSamplesStatePayload,
  SystemMotionLabRawEventRecordedPayload,
  SystemDesktopSettingsQueryPayload,
  SystemDesktopSettingsSyncCompletePayload,
  SystemDesktopObservationRequestPayload,
  SystemServerInfoPayload,
} from "../../types/protocol.js";
import {
  SPEECH_CUE_KINDS,
  SPEECH_CUE_POSITIONS,
} from "../../types/protocol.js";
import {
  PROTOCOL_SCHEMA_MANIFEST,
  PROTOCOL_VERSION,
  SCHEMA_MOTION_INTENT_V4,
  SCHEMA_OUTPUT_SEGMENT_V6,
} from "../../types/protocolSchema.generated.js";
import { SCHEMA_AUDIO_FEATURES_V1 } from "../../types/protocolSchema.generated.js";
import {
  asRecord,
  invalidPayload,
  optionalString,
  requiredBoolean,
  requiredNumber,
  requiredString,
  validateExactKeys,
  type PayloadParseResult,
} from "./payloadValidation.js";

export type { PayloadParseError, PayloadParseResult } from "./payloadValidation.js";
export { parseSystemModelSyncPayload } from "./modelSyncPayload.js";

function parseObjectPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<Record<string, unknown>> {
  const record = asRecord(envelope.payload);
  if (!record) {
    return invalidPayload(envelope.type, "payload", "object");
  }
  return { ok: true, payload: record };
}

function isAbsoluteUrlWithProtocol(
  value: string,
  protocols: readonly string[],
): boolean {
  try {
    return protocols.includes(new URL(value).protocol);
  } catch (_error) {
    return false;
  }
}

export function parseOutputSegmentPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<OutputSegmentPayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  if (record.payload.schema_version !== SCHEMA_OUTPUT_SEGMENT_V6) {
    return invalidPayload(envelope.type, "payload.schema_version", SCHEMA_OUTPUT_SEGMENT_V6);
  }
  const rootKeys = validateExactKeys(
    envelope.type,
    "payload",
    record.payload,
    ["schema_version", "sequence", "text", "audio", "motion", "speech", "images", "speaker_name", "avatar"],
  );
  if (!rootKeys.ok) return rootKeys;
  const sequence = record.payload.sequence;
  if (typeof sequence !== "number" || !Number.isSafeInteger(sequence) || sequence < 0) {
    return invalidPayload(envelope.type, "payload.sequence", "non-negative safe integer");
  }
  const text = parseSegmentTextSlot(envelope.type, record.payload.text);
  if (!text.ok) return text;
  const audio = parseSegmentAudioSlot(envelope.type, record.payload.audio);
  if (!audio.ok) return audio;
  if (audio.payload.state === "present" && text.payload.state !== "present") {
    return invalidPayload(
      envelope.type,
      "payload.text",
      "present canonical text when audio is present",
    );
  }
  const motion = parseSegmentMotionSlot(envelope.type, record.payload.motion);
  if (!motion.ok) return motion;
  if (motion.payload.state === "pending" && audio.payload.state !== "present") {
    return invalidPayload(envelope.type, "payload.motion", "pending motion requires file audio");
  }
  const speech = parseSegmentSpeechSlot(envelope.type, record.payload.speech);
  if (!speech.ok) return speech;
  const images = record.payload.images;
  if (!Array.isArray(images) || !images.every((item) => typeof item === "string")) {
    return invalidPayload(envelope.type, "payload.images", "string[]");
  }
  for (const key of ["speaker_name", "avatar"] as const) {
    if (key in record.payload && typeof record.payload[key] !== "string") {
      return invalidPayload(envelope.type, `payload.${key}`, "string");
    }
  }
  return {
    ok: true,
    payload: {
      schema_version: SCHEMA_OUTPUT_SEGMENT_V6,
      sequence,
      text: text.payload,
      audio: audio.payload,
      motion: motion.payload,
      speech: speech.payload,
      images,
      speaker_name: optionalString(record.payload.speaker_name) ?? "",
      avatar: optionalString(record.payload.avatar) ?? "",
    },
  }
}

export function parseOutputAudioFeaturesPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<OutputAudioFeaturesPayload> {
  const parsed = parseObjectPayload(envelope);
  if (!parsed.ok) return parsed;
  const payload = parsed.payload;
  if (payload.schema_version !== SCHEMA_AUDIO_FEATURES_V1) {
    return invalidPayload(
      envelope.type,
      "payload.schema_version",
      SCHEMA_AUDIO_FEATURES_V1,
    );
  }
  const keys = validateExactKeys(
    envelope.type,
    "payload",
    payload,
    [
      "schema_version",
      "sequence",
      "stream_id",
      "feature_seq",
      "frame_hop_ms",
      "status",
      "final",
      "frames",
      "reason",
    ],
  );
  if (!keys.ok) return keys;
  const sequence = requireSafeNonNegativeInteger(envelope.type, payload, "sequence");
  if (!sequence.ok) return sequence;
  const streamId = requiredString(envelope.type, payload, "stream_id");
  if (!streamId.ok || !streamId.payload.trim() || streamId.payload.length > 256) {
    return invalidPayload(envelope.type, "payload.stream_id", "non-empty bounded string");
  }
  const featureSeq = requireSafeNonNegativeInteger(envelope.type, payload, "feature_seq");
  if (!featureSeq.ok) return featureSeq;
  const frameHop = requiredNumber(envelope.type, payload, "frame_hop_ms");
  if (!frameHop.ok || Math.abs(frameHop.payload - 1000 / 30) > 1e-6) {
    return invalidPayload(envelope.type, "payload.frame_hop_ms", "1000 / 30 milliseconds");
  }
  const status = requiredString(envelope.type, payload, "status");
  if (
    !status.ok
    || !["ready", "unavailable", "failed"].includes(status.payload)
  ) {
    return invalidPayload(envelope.type, "payload.status", "audio feature status");
  }
  const final = requiredBoolean(envelope.type, payload, "final");
  if (!final.ok) return final;
  const reason = requiredString(envelope.type, payload, "reason");
  if (!reason.ok || new TextEncoder().encode(reason.payload).byteLength > 512) {
    return invalidPayload(envelope.type, "payload.reason", "UTF-8 string up to 512 bytes");
  }
  if (!Array.isArray(payload.frames) || payload.frames.length > 120) {
    return invalidPayload(envelope.type, "payload.frames", "array of at most 120 frames");
  }
  const frames: OutputAudioFeatureFrame[] = [];
  for (let index = 0; index < payload.frames.length; index += 1) {
    const frame = parseAudioFeatureFrame(envelope.type, payload.frames[index]);
    if (!frame.ok) return frame;
    const previous = frames.length > 0 ? frames[frames.length - 1] : undefined;
    if (previous && frame.payload.frame_index !== previous.frame_index + 1) {
      return invalidPayload(envelope.type, `payload.frames.${index}.frame_index`, "contiguous frame index");
    }
    if (Math.abs(frame.payload.t_ms - frame.payload.frame_index * frameHop.payload) > 1e-6) {
      return invalidPayload(envelope.type, `payload.frames.${index}.t_ms`, "frame_index * frame_hop_ms");
    }
    if (previous && frame.payload.t_ms <= previous.t_ms) {
      return invalidPayload(envelope.type, `payload.frames.${index}.t_ms`, "strictly increasing timestamp");
    }
    frames.push(frame.payload);
  }
  if (status.payload === "ready" ? reason.payload !== "" : frames.length > 0 || !final.payload || !reason.payload) {
    return invalidPayload(envelope.type, "payload.status", "consistent ready or terminal state");
  }
  return {
    ok: true,
    payload: {
      schema_version: SCHEMA_AUDIO_FEATURES_V1,
      sequence: sequence.payload,
      stream_id: streamId.payload,
      feature_seq: featureSeq.payload,
      frame_hop_ms: frameHop.payload,
      status: status.payload as OutputAudioFeaturesPayload["status"],
      final: final.payload,
      frames,
      reason: reason.payload,
    },
  };
}

function parseAudioFeatureFrame(
  type: string,
  value: unknown,
): PayloadParseResult<OutputAudioFeatureFrame> {
  const frame = asRecord(value);
  if (!frame) return invalidPayload(type, "payload.frames[]", "object");
  const keys = validateExactKeys(
    type,
    "payload.frames[]",
    frame,
    [
      "frame_index",
      "t_ms",
      "voiced",
      "speech_energy",
      "speech_emphasis",
      "lip_sync_intensity",
      "mouth_round",
      "mouth_wide",
      "speech_head_gain",
      "speech_body_gain",
      "posture_phase",
      "posture_strength",
    ],
  );
  if (!keys.ok) return keys;
  const frameIndex = requireSafeNonNegativeInteger(type, frame, "frame_index");
  if (!frameIndex.ok) return frameIndex;
  const timestamp = requiredNumber(type, frame, "t_ms");
  if (!timestamp.ok || timestamp.payload < 0) {
    return invalidPayload(type, "payload.frames[].t_ms", "non-negative finite number");
  }
  const voiced = requiredBoolean(type, frame, "voiced");
  if (!voiced.ok) return voiced;
  const values: Record<string, number> = {};
  for (const key of [
    "speech_energy",
    "speech_emphasis",
    "lip_sync_intensity",
    "mouth_round",
    "mouth_wide",
    "speech_head_gain",
    "speech_body_gain",
    "posture_strength",
  ] as const) {
    const parsed = requiredNumber(type, frame, key);
    if (!parsed.ok || parsed.payload < 0 || parsed.payload > 1) {
      return invalidPayload(type, `payload.frames[].${key}`, "normalized number");
    }
    values[key] = parsed.payload;
  }
  const posturePhase = requiredNumber(type, frame, "posture_phase");
  if (!posturePhase.ok || posturePhase.payload < 0 || posturePhase.payload >= 2 * Math.PI) {
    return invalidPayload(type, "payload.frames[].posture_phase", "radians in [0, 2π)");
  }
  return {
    ok: true,
    payload: {
      frame_index: frameIndex.payload,
      t_ms: timestamp.payload,
      voiced: voiced.payload,
      speech_energy: values.speech_energy,
      speech_emphasis: values.speech_emphasis,
      lip_sync_intensity: values.lip_sync_intensity,
      mouth_round: values.mouth_round,
      mouth_wide: values.mouth_wide,
      speech_head_gain: values.speech_head_gain,
      speech_body_gain: values.speech_body_gain,
      posture_phase: posturePhase.payload,
      posture_strength: values.posture_strength,
    },
  };
}

function requireSafeNonNegativeInteger(
  type: string,
  record: Record<string, unknown>,
  key: string,
): PayloadParseResult<number> {
  const value = record[key];
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    return invalidPayload(type, `payload.${key}`, "non-negative safe integer");
  }
  return { ok: true, payload: value };
}

export function parseOutputExecutionPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<OutputExecutionPayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  const rootKeys = validateExactKeys(
    envelope.type,
    "payload",
    record.payload,
    ["schema_version", "execution_id", "phase", "name", "arguments", "output", "error", "reason", "metadata"],
  );
  if (!rootKeys.ok) return rootKeys;
  if (record.payload.schema_version !== "ag99.execution.v1") {
    return invalidPayload(envelope.type, "payload.schema_version", "ag99.execution.v1");
  }
  const executionId = requiredString(envelope.type, record.payload, "execution_id");
  if (!executionId.ok) return executionId;
  const phase = requiredString(envelope.type, record.payload, "phase");
  if (!phase.ok) return phase;
  const name = requiredString(envelope.type, record.payload, "name");
  if (!name.ok) return name;
  if (
    !["requested", "started", "output", "completed", "failed", "cancelled", "approval_required"].includes(phase.payload)
  ) {
    return invalidPayload(envelope.type, "payload.phase", "supported execution phase");
  }
  const args = asRecord(record.payload.arguments);
  if (!args) return invalidPayload(envelope.type, "payload.arguments", "object");
  if (typeof record.payload.output !== "string") {
    return invalidPayload(envelope.type, "payload.output", "string");
  }
  if (record.payload.error !== null && !asRecord(record.payload.error)) {
    return invalidPayload(envelope.type, "payload.error", "object or null");
  }
  if (typeof record.payload.reason !== "string") {
    return invalidPayload(envelope.type, "payload.reason", "string");
  }
  const metadata = asRecord(record.payload.metadata);
  if (!metadata) return invalidPayload(envelope.type, "payload.metadata", "object");
  return {
    ok: true,
    payload: {
      schema_version: "ag99.execution.v1",
      execution_id: executionId.payload,
      phase: phase.payload as OutputExecutionPayload["phase"],
      name: name.payload,
      arguments: args,
      output: record.payload.output,
      error: record.payload.error === null ? null : asRecord(record.payload.error),
      reason: record.payload.reason,
      metadata,
    },
  };
}

function parseSegmentTextSlot(type: string, value: unknown): PayloadParseResult<OutputSegmentPayload["text"]> {
  const slot = asRecord(value);
  if (!slot) return invalidPayload(type, "payload.text", "segment text slot");
  if (slot.state === "absent") {
    const keys = validateExactKeys(type, "payload.text", slot, ["state"]);
    return keys.ok ? { ok: true, payload: { state: "absent" } } : keys;
  }
  if (slot.state === "present" && typeof slot.content === "string" && slot.content.trim()) {
    const keys = validateExactKeys(type, "payload.text", slot, ["state", "content"]);
    if (!keys.ok) return keys;
    return { ok: true, payload: { state: "present", content: slot.content.trim() } };
  }
  if (slot.state === "failed" && typeof slot.reason === "string" && slot.reason.trim()) {
    const keys = validateExactKeys(type, "payload.text", slot, ["state", "reason"]);
    if (!keys.ok) return keys;
    return { ok: true, payload: { state: "failed", reason: slot.reason.trim() } };
  }
  return invalidPayload(type, "payload.text", "valid tagged text slot");
}

function parseSegmentAudioSlot(type: string, value: unknown): PayloadParseResult<OutputSegmentPayload["audio"]> {
  const slot = asRecord(value);
  if (!slot) return invalidPayload(type, "payload.audio", "segment audio slot");
  if (slot.state === "absent") {
    const keys = validateExactKeys(type, "payload.audio", slot, ["state"]);
    return keys.ok ? { ok: true, payload: { state: "absent" } } : keys;
  }
  if (
    slot.state === "present"
    && typeof slot.url === "string"
    && slot.url.trim()
  ) {
    const keys = validateExactKeys(type, "payload.audio", slot, ["state", "url"]);
    if (!keys.ok) return keys;
    const url = slot.url.trim();
    if (!isAbsoluteUrlWithProtocol(url, ["http:", "https:"])) {
      return invalidPayload(type, "payload.audio.url", "absolute HTTP(S) URL");
    }
    return {
      ok: true,
      payload: { state: "present", url },
    };
  }
  if (slot.state === "failed" && typeof slot.reason === "string" && slot.reason.trim()) {
    const keys = validateExactKeys(type, "payload.audio", slot, ["state", "reason"]);
    if (!keys.ok) return keys;
    return { ok: true, payload: { state: "failed", reason: slot.reason.trim() } };
  }
  return invalidPayload(type, "payload.audio", "valid tagged audio slot");
}

export function parseSegmentMotionSlot(type: string, value: unknown): PayloadParseResult<OutputSegmentPayload["motion"]> {
  const slot = asRecord(value);
  if (!slot) return invalidPayload(type, "payload.motion", "segment motion slot");
  if (slot.state === "pending") {
    const keys = validateExactKeys(type, "payload.motion", slot, ["state"]);
    return keys.ok ? { ok: true, payload: { state: "pending" } } : keys;
  }
  if (slot.state === "absent") {
    const keys = validateExactKeys(type, "payload.motion", slot, ["state"]);
    return keys.ok ? { ok: true, payload: { state: "absent" } } : keys;
  }
  if (slot.state === "failed" && typeof slot.reason === "string" && slot.reason.trim()) {
    const keys = validateExactKeys(type, "payload.motion", slot, ["state", "reason"]);
    if (!keys.ok) return keys;
    return { ok: true, payload: { state: "failed", reason: slot.reason.trim() } };
  }
  const payload = asRecord(slot.payload);
  const schemaVersion = payload?.schema_version;
  const expectedMessageType = schemaVersion === SCHEMA_MOTION_INTENT_V4
    ? "engine.motion_intent"
    : null;
  if (
    slot.state === "present"
    && slot.message_type === "engine.motion_intent"
    && slot.message_type === expectedMessageType
    && typeof slot.mode === "string"
    && typeof slot.source === "string"
    && payload
  ) {
    const keys = validateExactKeys(
      type,
      "payload.motion",
      slot,
      ["state", "message_type", "mode", "source", "payload"],
    );
    if (!keys.ok) return keys;
    return {
      ok: true,
      payload: {
        state: "present",
        message_type: slot.message_type,
        mode: slot.mode,
        source: slot.source,
        payload,
      },
    };
  }
  return invalidPayload(type, "payload.motion", "valid tagged motion slot");
}

function parseSegmentSpeechSlot(
  type: string,
  value: unknown,
): PayloadParseResult<OutputSegmentPayload["speech"]> {
  const slot = asRecord(value);
  if (!slot) return invalidPayload(type, "payload.speech", "segment speech slot");
  if (slot.state === "absent") {
    const keys = validateExactKeys(type, "payload.speech", slot, ["state"]);
    return keys.ok ? { ok: true, payload: { state: "absent" } } : keys;
  }
  if (slot.state !== "present" || !Array.isArray(slot.cues)) {
    return invalidPayload(type, "payload.speech", "valid tagged speech slot");
  }
  const rootKeys = validateExactKeys(type, "payload.speech", slot, ["state", "cues"]);
  if (!rootKeys.ok) return rootKeys;
  if (slot.cues.length === 0 || slot.cues.length > 8) {
    return invalidPayload(type, "payload.speech.cues", "between 1 and 8 cues");
  }

  const cues: Extract<OutputSegmentPayload["speech"], { state: "present" }> = {
    state: "present",
    cues: [],
  };
  for (let index = 0; index < slot.cues.length; index += 1) {
    const cue = asRecord(slot.cues[index]);
    if (!cue) {
      return invalidPayload(type, `payload.speech.cues[${index}]`, "object");
    }
    const keys = validateExactKeys(
      type,
      `payload.speech.cues[${index}]`,
      cue,
      ["kind", "phrase_index", "position"],
    );
    if (!keys.ok) return keys;
    if (
      typeof cue.kind !== "string"
      || !(SPEECH_CUE_KINDS as readonly string[]).includes(cue.kind)
    ) {
      return invalidPayload(
        type,
        `payload.speech.cues[${index}].kind`,
        "supported speech cue kind",
      );
    }
    if (
      typeof cue.phrase_index !== "number"
      || !Number.isInteger(cue.phrase_index)
      || cue.phrase_index < 0
    ) {
      return invalidPayload(
        type,
        `payload.speech.cues[${index}].phrase_index`,
        "non-negative integer",
      );
    }
    if (
      typeof cue.position !== "string"
      || !(SPEECH_CUE_POSITIONS as readonly string[]).includes(cue.position)
    ) {
      return invalidPayload(
        type,
        `payload.speech.cues[${index}].position`,
        "before or after",
      );
    }
    cues.cues.push({
      kind: cue.kind as typeof SPEECH_CUE_KINDS[number],
      phrase_index: cue.phrase_index,
      position: cue.position as typeof SPEECH_CUE_POSITIONS[number],
    });
  }
  return { ok: true, payload: cues };
}

export function parseOutputTranscriptionPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<OutputTranscriptionPayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  const text = requiredString(envelope.type, record.payload, "text");
  if (!text.ok) return text;
  const stage = record.payload.stage;
  if (stage !== undefined && !["streaming", "final", "review"].includes(String(stage))) {
    return invalidPayload(envelope.type, "payload.stage", "streaming | final | review");
  }
  return {
    ok: true,
    payload: {
      text: text.payload,
      stage: (stage as OutputTranscriptionPayload["stage"]) ?? "final",
    },
  };
}

export function parseControlCompletionPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<ControlTurnFinishedPayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  const success = requiredBoolean(envelope.type, record.payload, "success");
  if (!success.ok) return success;
  const reason = record.payload.reason;
  if (reason !== undefined && typeof reason !== "string") {
    return invalidPayload(envelope.type, "payload.reason", "string | undefined");
  }
  if (
    envelope.type === "control.synth_finished"
    && !success.payload
    && (typeof reason !== "string" || !reason.trim())
  ) {
    return invalidPayload(envelope.type, "payload.reason", "nonempty string on failure");
  }
  return {
    ok: true,
    payload: {
      success: success.payload,
      reason,
    },
  };
}

export function parseControlErrorPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<ControlErrorPayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  const message = requiredString(envelope.type, record.payload, "message");
  return message.ok ? { ok: true, payload: { message: message.payload } } : message;
}

export function parseSystemMotionLabRawEventRecordedPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<SystemMotionLabRawEventRecordedPayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  const eventId = requiredString(envelope.type, record.payload, "event_id");
  if (!eventId.ok) return eventId;
  if (!eventId.payload.trim()) {
    return invalidPayload(envelope.type, "payload.event_id", "non-empty string");
  }
  return { ok: true, payload: { event_id: eventId.payload.trim() } };
}

export function parseSystemDesktopSettingsQueryPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<SystemDesktopSettingsQueryPayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  const requestId = requiredString(envelope.type, record.payload, "request_id");
  if (!requestId.ok) return requestId;
  if (!requestId.payload.trim()) {
    return invalidPayload(envelope.type, "payload.request_id", "non-empty string");
  }
  const key = requiredString(envelope.type, record.payload, "key");
  if (!key.ok) return key;
  if (!key.payload.trim()) {
    return invalidPayload(envelope.type, "payload.key", "non-empty string");
  }
  const action = requiredString(envelope.type, record.payload, "action");
  if (!action.ok) return action;
  if (action.payload !== "list" && action.payload !== "set") {
    return invalidPayload(envelope.type, "payload.action", "list or set");
  }
  const payload: SystemDesktopSettingsQueryPayload = {
    request_id: requestId.payload.trim(),
    key: key.payload.trim(),
    action: action.payload,
  };
  if (record.payload.value !== undefined) {
    const value = requiredString(envelope.type, record.payload, "value");
    if (!value.ok) return value;
    payload.value = value.payload;
  }
  return { ok: true, payload };
}

export function parseSystemDesktopSettingsSyncCompletePayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<SystemDesktopSettingsSyncCompletePayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  if (Object.keys(record.payload).length > 0) {
    return invalidPayload(envelope.type, "payload", "empty object");
  }
  return { ok: true, payload: {} };
}

export function parseSystemServerInfoPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<SystemServerInfoPayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  const wsUrl = requiredString(envelope.type, record.payload, "ws_url");
  if (!wsUrl.ok) return wsUrl;
  const httpBaseUrl = requiredString(envelope.type, record.payload, "http_base_url");
  if (!httpBaseUrl.ok) return httpBaseUrl;
  const normalizedWsUrl = wsUrl.payload.trim();
  if (!isAbsoluteUrlWithProtocol(normalizedWsUrl, ["ws:", "wss:"])) {
    return invalidPayload(envelope.type, "payload.ws_url", "absolute WS(S) URL");
  }
  const normalizedHttpBaseUrl = httpBaseUrl.payload.trim();
  if (!isAbsoluteUrlWithProtocol(normalizedHttpBaseUrl, ["http:", "https:"])) {
    return invalidPayload(envelope.type, "payload.http_base_url", "absolute HTTP(S) URL");
  }
  const autoStartMic = requiredBoolean(envelope.type, record.payload, "auto_start_mic");
  if (!autoStartMic.ok) return autoStartMic;
  const productVersion = optionalString(record.payload.product_version) ?? "unknown";
  const schemaManifest = parseSchemaManifest(envelope.type, record.payload.schema_manifest);
  if (!schemaManifest.ok) return schemaManifest;
  return {
    ok: true,
    payload: {
      ws_url: normalizedWsUrl,
      http_base_url: normalizedHttpBaseUrl,
      auto_start_mic: autoStartMic.payload,
      product_version: productVersion,
      schema_manifest: schemaManifest.payload,
    },
  };
}

function parseSchemaManifest(
  type: string,
  value: unknown,
): PayloadParseResult<SystemServerInfoPayload["schema_manifest"]> {
  const manifest = asRecord(value);
  if (!manifest) return invalidPayload(type, "payload.schema_manifest", "object");
  const manifestKeys = validateExactKeys(
    type,
    "payload.schema_manifest",
    manifest,
    ["protocol_version", "schemas"],
  );
  if (!manifestKeys.ok) return manifestKeys;
  if (manifest.protocol_version !== PROTOCOL_VERSION) {
    return invalidPayload(type, "payload.schema_manifest.protocol_version", PROTOCOL_VERSION);
  }
  const schemas = asRecord(manifest.schemas);
  if (!schemas) return invalidPayload(type, "payload.schema_manifest.schemas", "object");
  const expected = PROTOCOL_SCHEMA_MANIFEST.schemas;
  const schemaKeys = validateExactKeys(
    type,
    "payload.schema_manifest.schemas",
    schemas,
    Object.keys(expected),
  );
  if (!schemaKeys.ok) return schemaKeys;
  for (const [name, expectedVersion] of Object.entries(expected)) {
    if (schemas[name] !== expectedVersion) {
      return invalidPayload(
        type,
        `payload.schema_manifest.schemas.${name}`,
        expectedVersion,
      );
    }
  }
  return {
    ok: true,
    payload: {
      ...PROTOCOL_SCHEMA_MANIFEST,
    },
  };
}

export function parseMotionTuningSamplesStatePayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<SystemMotionTuningSamplesStatePayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  const samples = record.payload.samples;
  if (!Array.isArray(samples)) {
    return invalidPayload(envelope.type, "payload.samples", "array");
  }
  const rootError = record.payload.root_error;
  if (rootError !== undefined && typeof rootError !== "string") {
    return invalidPayload(envelope.type, "payload.root_error", "string | undefined");
  }
  const loadError = record.payload.load_error;
  if (loadError !== undefined && typeof loadError !== "string") {
    return invalidPayload(envelope.type, "payload.load_error", "string | undefined");
  }
  const diagnostics = record.payload.diagnostics;
  if (
    diagnostics !== undefined
    && (!Array.isArray(diagnostics) || !diagnostics.every((item) => typeof item === "string"))
  ) {
    return invalidPayload(envelope.type, "payload.diagnostics", "string[] | undefined");
  }
  const effectiveExamples = record.payload.effective_examples;
  if (effectiveExamples !== undefined && !Array.isArray(effectiveExamples)) {
    return invalidPayload(envelope.type, "payload.effective_examples", "array | undefined");
  }
  return {
    ok: true,
    payload: {
      root_error: rootError,
      samples,
      load_error: loadError,
      diagnostics,
      effective_examples: effectiveExamples as SystemMotionTuningSamplesStatePayload["effective_examples"],
    },
  };
}

export function parseSystemDesktopPresenceRequestPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<import("../../types/desktopPresence.js").DesktopPresenceRequest> {
  if (envelope.turn_id !== null || !isDesktopPresenceRequest(envelope.payload)) {
    return invalidPayload(envelope.type, "payload", "desktop presence v1 request without turn");
  }
  return { ok: true, payload: envelope.payload };
}

export function parseSystemDesktopObservationRequestPayload(
  envelope: ProtocolEnvelope<unknown>,
): PayloadParseResult<SystemDesktopObservationRequestPayload> {
  const record = parseObjectPayload(envelope);
  if (!record.ok) return record;
  if (envelope.turn_id !== null || record.payload.schema_version !== "ag99live.desktop_observation.v2") {
    return invalidPayload(envelope.type, "payload.schema_version", "observation v2 without turn");
  }
  const id = requiredString(envelope.type, record.payload, "request_id");
  if (!id.ok) return id;
  if (!id.payload.trim() || id.payload.length > 128) {
    return invalidPayload(envelope.type, "payload.request_id", "1..128 characters");
  }
  return { ok: true, payload: { schema_version: "ag99live.desktop_observation.v2", request_id: id.payload } };
}
