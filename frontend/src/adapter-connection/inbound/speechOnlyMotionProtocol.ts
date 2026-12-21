import type { ProtocolEnvelope, MotionPlanPayload } from "../../types/protocol.js";
import { SCHEMA_SPEECH_ONLY_MOTION_V1 } from "../../types/protocolSchema.generated.js";
import { parseSemanticParameterPlan } from "../../model-engine/planParser.js";
import { INBOUND_MESSAGE_TYPES } from "../core/protocolMessageTypes.js";

export interface SpeechOnlyMotionProfileIdentity {
  modelId: string;
  profileId: string;
  profileRevision: number;
}

export interface SpeechOnlyMotionSegmentIdentity {
  turnId: string;
  messageId: string;
  coreTurnId: string;
  personaResultId: string;
  segmentIndex: number;
  streamId: string;
}

export interface SpeechOnlyMotionRequestPayload {
  schema_version: typeof SCHEMA_SPEECH_ONLY_MOTION_V1;
  request_id: string;
  core_turn_id: string;
  persona_result_id: string;
  segment_index: number;
  stream_id: string;
  model_id: string;
  profile_id: string;
  profile_revision: number;
}

export type SpeechOnlyMotionResult =
  | {
      state: "present";
      identity: SpeechOnlyMotionSegmentIdentity;
      profile: SpeechOnlyMotionProfileIdentity;
      plan: MotionPlanPayload;
    }
  | {
      state: "failed";
      identity: SpeechOnlyMotionSegmentIdentity;
      profile: SpeechOnlyMotionProfileIdentity;
      reason: string;
    };

interface SpeechOnlyMotionResultPayload {
  schema_version: typeof SCHEMA_SPEECH_ONLY_MOTION_V1;
  request_id: string;
  core_turn_id: string;
  persona_result_id: string;
  segment_index: number;
  stream_id: string;
  model_id: string;
  profile_id: string;
  profile_revision: number;
  state: "present" | "failed";
  plan?: MotionPlanPayload;
  reason?: string;
}

interface PendingRequest {
  identity: SpeechOnlyMotionSegmentIdentity;
  profile: SpeechOnlyMotionProfileIdentity;
  resolve: (result: SpeechOnlyMotionResult) => void;
  timer: ReturnType<typeof setTimeout>;
}

const REQUEST_TIMEOUT_MS = 250;
const MAX_PENDING_REQUESTS = 64;

export function createSpeechOnlyMotionRequestBroker(options: {
  getProfileIdentity: () => SpeechOnlyMotionProfileIdentity | null;
  createRequestId: () => string;
  send: (
    payload: SpeechOnlyMotionRequestPayload,
    turnId: string,
    messageId: string,
  ) => boolean;
}) {
  const pending = new Map<string, PendingRequest>();
  const pendingBySegment = new Map<string, string>();

  function segmentKey(identity: SpeechOnlyMotionSegmentIdentity): string {
    return `${identity.turnId.length}:${identity.turnId}:${identity.messageId.length}:${identity.messageId}`;
  }

  function finish(
    requestId: string,
    result: SpeechOnlyMotionResult,
  ): boolean {
    const request = pending.get(requestId);
    if (!request) return false;
    clearTimeout(request.timer);
    pending.delete(requestId);
    pendingBySegment.delete(segmentKey(request.identity));
    request.resolve(result);
    return true;
  }

  function request(
    identity: SpeechOnlyMotionSegmentIdentity,
  ): Promise<SpeechOnlyMotionResult> {
    const existingId = pendingBySegment.get(segmentKey(identity));
    const existing = existingId ? pending.get(existingId) : undefined;
    if (existing) {
      return new Promise((resolve) => {
        const originalResolve = existing.resolve;
        existing.resolve = (result) => {
          originalResolve(result);
          resolve(result);
        };
      });
    }
    if (pending.size >= MAX_PENDING_REQUESTS) {
      return Promise.resolve(failed(identity, null, "speech_only_motion_request_capacity_exceeded"));
    }
    const profile = options.getProfileIdentity();
    if (!profile) {
      return Promise.resolve(failed(identity, null, "speech_only_motion_profile_unavailable"));
    }

    const requestId = options.createRequestId();
    const payload: SpeechOnlyMotionRequestPayload = {
      schema_version: SCHEMA_SPEECH_ONLY_MOTION_V1,
      request_id: requestId,
      core_turn_id: identity.coreTurnId,
      persona_result_id: identity.personaResultId,
      segment_index: identity.segmentIndex,
      stream_id: identity.streamId,
      model_id: profile.modelId,
      profile_id: profile.profileId,
      profile_revision: profile.profileRevision,
    };
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        finish(requestId, failed(identity, profile, "speech_only_motion_request_timeout"));
      }, REQUEST_TIMEOUT_MS);
      pending.set(requestId, { identity, profile, resolve, timer });
      pendingBySegment.set(segmentKey(identity), requestId);
      if (!options.send(payload, identity.turnId, identity.messageId)) {
        finish(requestId, failed(identity, profile, "speech_only_motion_request_send_failed"));
      }
    });
  }

  function receive(envelope: ProtocolEnvelope<unknown>): boolean {
    if (envelope.type !== INBOUND_MESSAGE_TYPES.SYSTEM_SPEECH_ONLY_MOTION_RESULT) return false;
    let payload: SpeechOnlyMotionResultPayload;
    try {
      payload = parseResultPayload(envelope.payload);
    } catch (error) {
      console.warn("[SpeechOnlyMotion] result rejected.", error);
      return true;
    }
    const request = pending.get(payload.request_id);
    if (!request) return true;
    const identityMatches = envelope.turn_id === request.identity.turnId
      && envelope.message_id === request.identity.messageId
      && payload.core_turn_id === request.identity.coreTurnId
      && payload.persona_result_id === request.identity.personaResultId
      && payload.segment_index === request.identity.segmentIndex
      && payload.stream_id === request.identity.streamId;
    const profileMatches = payload.model_id === request.profile.modelId
      && payload.profile_id === request.profile.profileId
      && payload.profile_revision === request.profile.profileRevision;
    if (!identityMatches || !profileMatches) {
      finish(
        payload.request_id,
        failed(
          request.identity,
          request.profile,
          "speech_only_motion_result_identity_mismatch",
        ),
      );
      return true;
    }
    const currentProfile = options.getProfileIdentity();
    if (!sameProfile(currentProfile, request.profile)) {
      finish(
        payload.request_id,
        failed(request.identity, request.profile, "speech_only_motion_profile_changed"),
      );
      return true;
    }
    finish(
      payload.request_id,
      payload.state === "present"
        ? {
            state: "present",
            identity: request.identity,
            profile: request.profile,
            plan: payload.plan!,
          }
        : {
            state: "failed",
            identity: request.identity,
            profile: request.profile,
            reason: payload.reason!,
          },
    );
    return true;
  }

  function cancelTurn(turnId: string): void {
    for (const [requestId, request] of pending) {
      if (request.identity.turnId !== turnId) continue;
      finish(
        requestId,
        failed(request.identity, request.profile, "speech_only_motion_turn_terminated"),
      );
    }
  }

  function reset(): void {
    for (const [requestId, request] of pending) {
      finish(
        requestId,
        failed(request.identity, request.profile, "speech_only_motion_connection_reset"),
      );
    }
  }

  return { request, receive, cancelTurn, reset };
}

function parseResultPayload(value: unknown): SpeechOnlyMotionResultPayload {
  if (!isRecord(value)) throw new Error("speech_only_motion_result_payload_invalid");
  const baseKeys = [
    "schema_version",
    "request_id",
    "core_turn_id",
    "persona_result_id",
    "segment_index",
    "stream_id",
    "model_id",
    "profile_id",
    "profile_revision",
    "state",
  ];
  if (value.schema_version !== SCHEMA_SPEECH_ONLY_MOTION_V1
    || (value.state !== "present" && value.state !== "failed")) {
    throw new Error("speech_only_motion_result_schema_or_state_invalid");
  }
  for (const key of [
    "request_id",
    "core_turn_id",
    "persona_result_id",
    "stream_id",
    "model_id",
    "profile_id",
  ]) {
    requireString(value[key], key);
  }
  requireIndex(value.segment_index);
  requirePositiveInteger(value.profile_revision, "profile_revision");

  const expectedKeys = value.state === "present"
    ? [...baseKeys, "plan"]
    : [...baseKeys, "reason"];
  if (!hasExactKeys(value, expectedKeys)) {
    throw new Error("speech_only_motion_result_fields_invalid");
  }
  if (JSON.stringify(value).length > 65_536) {
    throw new Error("speech_only_motion_result_too_large");
  }
  if (value.state === "present") {
    const parsed = parseSemanticParameterPlan(value.plan);
    if (!parsed.ok) {
      throw new Error(`speech_only_motion_result_plan_invalid:${parsed.reason}`);
    }
    if (parsed.value.model_id !== value.model_id
      || parsed.value.profile_id !== value.profile_id
      || parsed.value.profile_revision !== value.profile_revision) {
      throw new Error("speech_only_motion_result_plan_identity_mismatch");
    }
    return { ...(value as unknown as SpeechOnlyMotionResultPayload), plan: parsed.value };
  }
  const reason = requireString(value.reason, "reason");
  if (reason.length > 256) throw new Error("speech_only_motion_result_reason_invalid");
  return value as unknown as SpeechOnlyMotionResultPayload;
}

function failed(
  identity: SpeechOnlyMotionSegmentIdentity,
  profile: SpeechOnlyMotionProfileIdentity | null,
  reason: string,
): SpeechOnlyMotionResult {
  return {
    state: "failed",
    identity,
    profile: profile ?? { modelId: "", profileId: "", profileRevision: 0 },
    reason,
  };
}

function sameProfile(
  left: SpeechOnlyMotionProfileIdentity | null,
  right: SpeechOnlyMotionProfileIdentity,
): boolean {
  return left?.modelId === right.modelId
    && left.profileId === right.profileId
    && left.profileRevision === right.profileRevision;
}

function requireString(value: unknown, field: string): string {
  if (typeof value !== "string" || !value.trim() || [...value].length > 256) {
    throw new Error(`speech_only_motion_${field}_invalid`);
  }
  return value;
}

function requireIndex(value: unknown): void {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0 || value >= 256) {
    throw new Error("speech_only_motion_segment_index_invalid");
  }
}

function requirePositiveInteger(value: unknown, field: string): void {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value <= 0) {
    throw new Error(`speech_only_motion_${field}_invalid`);
  }
}

function hasExactKeys(value: Record<string, unknown>, keys: readonly string[]): boolean {
  return Object.keys(value).length === keys.length
    && keys.every((key) => Object.prototype.hasOwnProperty.call(value, key));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}
