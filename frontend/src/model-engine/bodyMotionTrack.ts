import type { SemanticAxisProfile } from "../types/semantic-axis-profile.js";
import {
  SCHEMA_BODY_MOTION_TRACK_V1,
  type BodyMotionPlaybackTrack,
  type BodyMotionTrack,
} from "../types/bodyMotionTrack.js";

const ARDY_BODY_AXIS_IDS = new Set([
  "head_yaw",
  "head_pitch",
  "head_roll",
  "body_yaw",
  "body_pitch",
  "body_roll",
]);
const ARDY_FRAME_COUNT = 40;
const ARDY_FPS = 20;

export type BodyMotionPreviewParseResult =
  | { ok: true; track: BodyMotionPlaybackTrack }
  | { ok: false; reason: string };

export function parseBodyMotionPreview(
  requestId: string,
  payload: unknown,
  profile: SemanticAxisProfile,
  nowEpochMs = Date.now(),
): BodyMotionPreviewParseResult {
  const record = asRecord(payload);
  if (!record) return { ok: false, reason: "body_motion_preview_payload_invalid" };
  if (
    !isFiniteNumber(record.expires_at_epoch_ms)
    || record.expires_at_epoch_ms <= nowEpochMs
  ) {
    return { ok: false, reason: "body_motion_preview_expired" };
  }
  const rawTrack = asRecord(record.track);
  if (!rawTrack) return { ok: false, reason: "body_motion_track_invalid" };
  if (rawTrack.schema_version !== SCHEMA_BODY_MOTION_TRACK_V1) {
    return { ok: false, reason: "body_motion_track_schema_invalid" };
  }
  if (
    rawTrack.model_id !== profile.model_id
    || rawTrack.profile_id !== profile.profile_id
    || rawTrack.profile_revision !== profile.revision
  ) {
    return { ok: false, reason: "body_motion_track_profile_mismatch" };
  }
  if (
    rawTrack.source_schema !== "ardy.motion_chunk.v1"
    || !Number.isInteger(rawTrack.source_start_frame)
    || (rawTrack.source_start_frame as number) < 0
    || rawTrack.fps !== ARDY_FPS
    || rawTrack.frame_count !== ARDY_FRAME_COUNT
  ) {
    return { ok: false, reason: "body_motion_track_timing_invalid" };
  }
  if (
    !Array.isArray(rawTrack.channels)
    || rawTrack.channels.length === 0
    || rawTrack.channels.length > ARDY_BODY_AXIS_IDS.size
  ) {
    return { ok: false, reason: "body_motion_track_channels_invalid" };
  }

  const axesById = new Map(profile.axes.map((axis) => [axis.id, axis]));
  const usedParameters = new Set<string>();
  const channels: BodyMotionPlaybackTrack["channels"] = [];
  for (const rawChannel of rawTrack.channels) {
    const channel = asRecord(rawChannel);
    if (!channel) return { ok: false, reason: "body_motion_track_channel_invalid" };
    const axisId = readNonEmptyString(channel.axis_id);
    const parameterId = readNonEmptyString(channel.parameter_id);
    if (!axisId || !parameterId || !ARDY_BODY_AXIS_IDS.has(axisId)) {
      return { ok: false, reason: "body_motion_track_channel_identity_invalid" };
    }
    if (usedParameters.has(parameterId)) {
      return { ok: false, reason: "body_motion_track_parameter_duplicate" };
    }
    const axis = axesById.get(axisId);
    const binding = axis?.parameter_bindings.find(
      (candidate) => candidate.parameter_id === parameterId,
    );
    if (
      !axis
      || (axis.control_role !== "primary" && axis.control_role !== "hint")
      || !binding
    ) {
      return { ok: false, reason: "body_motion_track_binding_not_permitted" };
    }
    if (
      !isFiniteNumber(channel.weight)
      || channel.weight <= 0
      || channel.weight > 1
      || channel.weight > binding.default_weight
      || !Array.isArray(channel.values)
      || channel.values.length !== ARDY_FRAME_COUNT
      || channel.values.some(
        (value) => !isFiniteNumber(value)
          || value < binding.output_range[0]
          || value > binding.output_range[1],
      )
    ) {
      return { ok: false, reason: "body_motion_track_values_invalid" };
    }
    usedParameters.add(parameterId);
    channels.push({
      axis_id: axisId,
      parameter_id: parameterId,
      weight: channel.weight,
      values: [...channel.values] as number[],
    });
  }

  return {
    ok: true,
    track: {
      track_id: requestId,
      fps: ARDY_FPS,
      frame_count: ARDY_FRAME_COUNT,
      channels,
    },
  };
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function readNonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}
