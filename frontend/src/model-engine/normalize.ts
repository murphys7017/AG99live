import type {
  PerformanceCurveHint,
  MotionAxisValueMap,
  MotionAxisValueStep,
  SemanticMotionIntent,
} from "../types/protocol.js";
import {
  SCHEMA_MOTION_INTENT_V4,
  SCHEMA_PERFORMANCE_CURVE_HINT_V1,
} from "../types/protocol.js";
import {
  MAX_MOTION_DURATION_MS,
  MAX_MOTION_SEQUENCE_STEPS,
  MAX_TIMED_EXPRESSION_STEPS,
  MIN_MOTION_DURATION_MS,
  MIN_MOTION_SEQUENCE_STEPS,
} from "./constants.js";
import type {
  MotionPayloadNormalizationResult,
  NormalizedMotionPayload,
  ExpressionIntensityMetadata,
} from "../types/motion.js";
import type { ParseResult } from "./planParser.js";
import {
  isFiniteNumber,
  isObject,
  normalizeStringArray,
  normalizeText,
} from "../utils/guards.js";

function normalizeAxisValuesV4(value: unknown): MotionAxisValueMap | null {
  if (!isObject(value)) {
    return null;
  }
  const axisValues: MotionAxisValueMap = {};
  for (const [axisId, rawValue] of Object.entries(value)) {
    const normalizedAxisId = normalizeText(axisId);
    if (!normalizedAxisId || !isFiniteNumber(rawValue)) {
      return null;
    }
    axisValues[normalizedAxisId] = rawValue;
  }
  return Object.keys(axisValues).length > 0 ? axisValues : null;
}

export function normalizeMotionStepsV4(value: unknown): MotionAxisValueStep[] | null {
  if (
    !Array.isArray(value)
    || value.length < MIN_MOTION_SEQUENCE_STEPS
    || value.length > MAX_MOTION_SEQUENCE_STEPS
  ) {
    return null;
  }
  const steps: MotionAxisValueStep[] = [];
  const timed = isObject(value[0]) && "ms" in value[0];
  if (timed && value.length > MAX_TIMED_EXPRESSION_STEPS) return null;
  let elapsedMs = 0;
  for (const rawStep of value) {
    if (!isObject(rawStep)) {
      return null;
    }
    if (timed) {
      const ms = rawStep.ms;
      if (Object.keys(rawStep).length !== 2 || !isObject(rawStep.axis_values)
        || !isFiniteNumber(ms) || !Number.isInteger(ms) || ms < 1
        || elapsedMs + ms > MAX_MOTION_DURATION_MS) return null;
      const axes = Object.keys(rawStep.axis_values).length ? normalizeAxisValuesV4(rawStep.axis_values) : {};
      if (!axes) return null;
      steps.push({ ms, axis_values: axes });
      elapsedMs += ms;
      continue;
    }
    const unknownFields = Object.keys(rawStep).filter(
      (field) => field !== "axis_values" && field !== "duration_weight",
    );
    if (unknownFields.length > 0) {
      return null;
    }
    const axisValues = normalizeAxisValuesV4(rawStep.axis_values);
    const durationWeight = rawStep.duration_weight;
    if (
      !axisValues
      || !isFiniteNumber(durationWeight)
      || !Number.isInteger(durationWeight)
      || durationWeight < 1
      || durationWeight > 3
    ) {
      return null;
    }
    steps.push({
      axis_values: axisValues,
      duration_weight: durationWeight as 1 | 2 | 3,
    });
  }
  return steps;
}

function normalizeIntentTags(value: unknown): string[] | null {
  if (!Array.isArray(value)) {
    return null;
  }
  const tags: string[] = [];
  for (const item of value) {
    const tag = normalizeText(item);
    if (tag && !tags.includes(tag)) {
      tags.push(tag);
    }
  }
  return tags.length > 0 ? tags.slice(0, 6) : null;
}

const CURVE_FAMILIES = [
  "default",
  "quick_in_hold_soft_out",
  "slow_in_hold_quick_out",
  "pulse_then_settle",
  "soft_breathe",
] as const;
const CURVE_ENTRIES = ["instant", "quick", "soft", "slow"] as const;
const CURVE_HOLDS = ["short", "steady", "long", "breathing"] as const;
const CURVE_EXITS = ["quick", "soft", "slow"] as const;
const CURVE_EMPHASES = ["none", "early", "middle", "late", "punctuated"] as const;
const CURVE_ENERGIES = ["low", "medium", "high", "teasing", "calm"] as const;

export function normalizeTurnId(turnId: string | null): string | null {
  const normalized = normalizeText(turnId);
  return normalized || null;
}

function warnNormalizeFailure(reason: string, value: unknown): void {
  console.warn("[ModelEngine] motion payload rejected:", reason, value);
}

function parseSemanticMotionIntent(value: unknown): ParseResult<SemanticMotionIntent> {
  if (!isObject(value)) {
    return { ok: false, reason: "motion_intent_not_object" };
  }

  const schemaVersion = normalizeText(value.schema_version);
  if (schemaVersion !== SCHEMA_MOTION_INTENT_V4) {
    return { ok: false, reason: "motion_intent.invalid_schema_version" };
  }

  const profileId = normalizeText(value.profile_id);
  const modelId = normalizeText(value.model_id);
  const profileRevision = value.profile_revision;
  if (!profileId) {
    return { ok: false, reason: "motion_intent.profile_id_empty" };
  }
  if (!modelId) {
    return { ok: false, reason: "motion_intent.model_id_empty" };
  }
  if (
    typeof profileRevision !== "number"
    || !Number.isInteger(profileRevision)
    || profileRevision <= 0
  ) {
    return { ok: false, reason: "motion_intent.profile_revision_invalid" };
  }

  const modeRaw = normalizeText(value.mode || "expressive").toLowerCase();
  if (modeRaw !== "idle" && modeRaw !== "expressive") {
    return { ok: false, reason: "motion_intent.invalid_mode" };
  }
  const mode: "idle" | "expressive" = modeRaw;

  const hasMotionSteps = Object.prototype.hasOwnProperty.call(value, "motion_steps");
  const hasMotionResource = Object.prototype.hasOwnProperty.call(value, "motion_resource_id");
  const motionSteps = hasMotionSteps ? normalizeMotionStepsV4(value.motion_steps) : null;
  const motionResourceId = normalizeText(value.motion_resource_id) || undefined;
  if (hasMotionSteps && !motionSteps) {
    return { ok: false, reason: "motion_intent_v4.invalid_motion_steps" };
  }
  if (Object.prototype.hasOwnProperty.call(value, "axis_levels")
    || Object.prototype.hasOwnProperty.call(value, "axis_values")) {
    return { ok: false, reason: "motion_intent_v4.motion_steps_required" };
  }
  if (Object.prototype.hasOwnProperty.call(value, "axes")) {
    return { ok: false, reason: "motion_intent_v4.invalid_axis_levels" };
  }
  if (hasMotionResource && !motionResourceId) {
    return { ok: false, reason: "motion_intent_v4.motion_resource_id_empty" };
  }
  if (
    Number(hasMotionSteps) + Number(hasMotionResource) !== 1
  ) {
    return { ok: false, reason: "motion_intent_v4.invalid_motion_shape" };
  }

  const emotionLabel = normalizeText(value.emotion_label);
  if (!emotionLabel) {
    return { ok: false, reason: "motion_intent.emotion_label_empty" };
  }
  const intentTags = normalizeIntentTags(value.intent_tags);
  if (!intentTags) {
    return { ok: false, reason: "motion_intent.intent_tags_empty" };
  }

  const durationHintRaw = value.duration_hint_ms;
  let durationHintMs: number | null = null;
  if (durationHintRaw !== undefined && durationHintRaw !== null) {
    if (!isFiniteNumber(durationHintRaw)) {
      return { ok: false, reason: "motion_intent.duration_hint_ms_not_number" };
    }
    if (durationHintRaw < 0) {
      return { ok: false, reason: "motion_intent.duration_hint_ms_negative" };
    }
    durationHintMs = Math.round(durationHintRaw);
    if (durationHintMs < MIN_MOTION_DURATION_MS || durationHintMs > MAX_MOTION_DURATION_MS) {
      return { ok: false, reason: "motion_intent.duration_hint_ms_out_of_range" };
    }
  }

  const rawPerformanceCurveHint = value.performance_curve_hint;
  let performanceCurveHint: PerformanceCurveHint | undefined;
  if (rawPerformanceCurveHint !== undefined) {
    performanceCurveHint = normalizePerformanceCurveHint(rawPerformanceCurveHint);
    if (!performanceCurveHint) {
      return { ok: false, reason: "motion_intent.performance_curve_hint_invalid" };
    }
  }

  const common = {
    profile_id: profileId,
    profile_revision: profileRevision,
    model_id: modelId,
    mode,
    intent_tags: intentTags,
    emotion_label: emotionLabel,
    duration_hint_ms: durationHintMs,
    performance_curve_hint: performanceCurveHint,
    summary: normalizeMotionVisibilitySummary(value.summary),
  };
  if (Object.prototype.hasOwnProperty.call(value, "resource_id")) {
      return {
        ok: false,
        reason: "motion_intent_v4.resource_id_forbidden_use_typed_resource_fields",
      };
  }
  const expressionResourceId = normalizeText(value.expression_resource_id) || undefined;
  if (expressionResourceId && motionResourceId) {
    return { ok: false, reason: "motion_intent_v4.multiple_resource_layers_forbidden" };
  }
  if (motionResourceId) {
    if (value.duration_hint_ms !== undefined || value.performance_curve_hint !== undefined) {
      return { ok: false, reason: "motion_intent_v4.motion_resource_timing_fields_forbidden" };
    }
    return {
      ok: true,
      value: {
        ...common,
        schema_version: SCHEMA_MOTION_INTENT_V4,
        motion_resource_id: motionResourceId,
      },
    };
  }
  if (motionSteps) {
      return {
        ok: true,
        value: {
          ...common,
          schema_version: SCHEMA_MOTION_INTENT_V4,
          motion_steps: motionSteps,
          expression_resource_id: expressionResourceId,
        },
      };
  }
  return { ok: false, reason: "motion_intent_v4.motion_steps_required" };
}

function normalizePerformanceCurveHint(value: unknown): PerformanceCurveHint | undefined {
  if (!isObject(value)) {
    return undefined;
  }
  if (normalizeText(value.schema_version) !== SCHEMA_PERFORMANCE_CURVE_HINT_V1) {
    return undefined;
  }
  const curveFamily = normalizeEnum(value.curve_family, CURVE_FAMILIES);
  const entry = normalizeEnum(value.entry, CURVE_ENTRIES);
  const hold = normalizeEnum(value.hold, CURVE_HOLDS);
  const exit = normalizeEnum(value.exit, CURVE_EXITS);
  const emphasis = normalizeEnum(value.emphasis, CURVE_EMPHASES);
  const energy = normalizeEnum(value.energy, CURVE_ENERGIES);
  if (!curveFamily || !entry || !hold || !exit || !emphasis || !energy) {
    return undefined;
  }

  return {
    schema_version: SCHEMA_PERFORMANCE_CURVE_HINT_V1,
    curve_family: curveFamily,
    entry,
    hold,
    exit,
    emphasis,
    energy,
  };
}

function normalizeEnum<T extends string>(
  value: unknown,
  allowed: readonly T[],
): T | undefined {
  const normalized = normalizeText(value).toLowerCase();
  return allowed.includes(normalized as T) ? normalized as T : undefined;
}

export function normalizeMotionPayload(
  value: unknown,
): MotionPayloadNormalizationResult {
  if (!isObject(value)) {
    warnNormalizeFailure("motion_payload_not_object", value);
    return { ok: false, reason: "motion_payload_not_object" };
  }

  const schemaVersion = normalizeText(value.schema_version);
  if (schemaVersion === SCHEMA_MOTION_INTENT_V4) {
    const hasExpressionIntensity = Object.prototype.hasOwnProperty.call(
      value,
      "expression_intensity",
    );
    const expressionIntensity = hasExpressionIntensity
      ? normalizeExpressionIntensityMetadata(value.expression_intensity)
      : null;
    if (hasExpressionIntensity && !expressionIntensity) {
      warnNormalizeFailure("motion_payload_expression_intensity_invalid", value);
      return {
        ok: false,
        reason: "motion_payload_expression_intensity_invalid",
      };
    }
    const intent = parseSemanticMotionIntent(value);
    if (!intent.ok) {
      warnNormalizeFailure(intent.reason, value);
      return { ok: false, reason: intent.reason };
    }
    return {
      ok: true,
      payload: {
        kind: "semantic_intent",
        intent: intent.value,
        ...(expressionIntensity ? { expressionIntensity } : {}),
      },
    };
  }

  warnNormalizeFailure(
    schemaVersion
      ? `unsupported_motion_payload:${schemaVersion}`
      : "invalid_motion_payload",
    value,
  );
  return {
    ok: false,
    reason: schemaVersion
      ? `unsupported_motion_payload:${schemaVersion}`
      : "invalid_motion_payload",
  };
}

function normalizeExpressionIntensityMetadata(
  value: unknown,
): ExpressionIntensityMetadata | null {
  if (!isObject(value)) {
    return null;
  }
  const level = value.level;
  const peakScore = value.peak_score;
  const primaryTravelPercent = value.primary_travel_percent;
  const secondaryTravelPercent = value.secondary_travel_percent;
  if (
    typeof level !== "number"
    || !Number.isInteger(level)
    || level < 0
    || level > 3
    || !isFiniteNumber(peakScore)
    || !Number.isInteger(peakScore)
    || peakScore < 0
    || peakScore > 10
    || !isFiniteNumber(primaryTravelPercent)
    || !Number.isInteger(primaryTravelPercent)
    || primaryTravelPercent < 0
    || primaryTravelPercent > 100
    || !isFiniteNumber(secondaryTravelPercent)
    || !Number.isInteger(secondaryTravelPercent)
    || secondaryTravelPercent < 0
    || secondaryTravelPercent > 100
    || (level === 0
      && (primaryTravelPercent !== 0 || secondaryTravelPercent !== 0))
    || (level > 0
      && (primaryTravelPercent === 0 || secondaryTravelPercent === 0))
  ) {
    return null;
  }
  return {
    level: level as ExpressionIntensityMetadata["level"],
    peakScore,
    primaryTravelPercent,
    secondaryTravelPercent,
  };
}

function normalizeMotionVisibilitySummary(value: unknown): SemanticMotionIntent["summary"] {
  if (!isObject(value)) {
    return undefined;
  }
  return {
    axis_count: isFiniteNumber(value.axis_count) ? Math.round(value.axis_count) : undefined,
    active_groups: normalizeStringArray(value.active_groups),
    skeleton_groups: normalizeStringArray(value.skeleton_groups),
    skeleton_groups_present: normalizeStringArray(value.skeleton_groups_present),
    missing_skeleton_groups: normalizeStringArray(value.missing_skeleton_groups),
    max_delta_from_neutral: isFiniteNumber(value.max_delta_from_neutral)
      ? value.max_delta_from_neutral
      : undefined,
    neutralish_axis_count: isFiniteNumber(value.neutralish_axis_count)
      ? Math.round(value.neutralish_axis_count)
      : undefined,
    expressive_axis_count: isFiniteNumber(value.expressive_axis_count)
      ? Math.round(value.expressive_axis_count)
      : undefined,
    neutralish_axes: normalizeStringArray(value.neutralish_axes),
    expressive_axes: normalizeStringArray(value.expressive_axes),
    outside_soft_range_axes: normalizeStringArray(value.outside_soft_range_axes),
    pose_descriptors: normalizeStringArray(value.pose_descriptors),
  };
}
