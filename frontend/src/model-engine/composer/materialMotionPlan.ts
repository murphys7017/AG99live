import type {
  ModelSummary,
  MotionAxisValueStep,
  MotionPlanPayload,
  NormalizedSemanticMotionIntent,
} from "../../types/protocol.js";
import type { ModelEngineSettings } from "../settings.js";
import { parseSemanticParameterPlan } from "../planParser.js";
import { compileParameterMotionIntent } from "../compiler/compileParameterMotionIntent.js";
import {
  loadMaterialMotionCurves,
  type SampledMaterialMotionCurve,
} from "./motionMaterialCurve.js";
import type { MaterialMotionCurveTrackReference } from "./materialMotionComposer.js";

const MATERIAL_CURVE_SAMPLE_RATE = 30;
const MAX_MATERIAL_CURVE_KEYFRAMES = 451;

export type MaterialMotionPlanResult =
  | { ok: true; plan: MotionPlanPayload }
  | { ok: false; reason: string };

export async function compileMaterialMotionPlan(options: {
  model: ModelSummary;
  intent: Extract<NormalizedSemanticMotionIntent, { motion_steps: MotionAxisValueStep[] }>;
  curveTracks: readonly MaterialMotionCurveTrackReference[];
  settings: ModelEngineSettings;
  actionId: string;
  pacing?: "ambient" | "interaction";
}): Promise<MaterialMotionPlanResult> {
  const pacing = options.pacing ?? "ambient";
  const compiled = compileParameterMotionIntent(options.intent, {
    model: options.model,
    source: pacing === "ambient" ? "idle_motion" : "material_composition",
    motionSource: "material_composition",
    speechActive: pacing === "interaction",
    settings: options.settings,
    samplingIdentity: {
      turnId: pacing,
      messageId: options.actionId,
    },
  });
  if (!compiled.ok || !compiled.plan) {
    return {
      ok: false,
      reason: `material_motion_semantic_compile_failed:${compiled.reason}`,
    };
  }

  const loaded = await loadMaterialMotionCurves(options.model, options.curveTracks);
  if (!loaded.ok) {
    return { ok: false, reason: loaded.reason };
  }
  if (loaded.tracks.length !== options.curveTracks.length) {
    return { ok: false, reason: "material_motion_curve_track_count_mismatch" };
  }

  const keyframesByParameter = new Map<string, NonNullable<
    MotionPlanPayload["parameters"][number]["keyframes"]
  >>();
  for (let index = 0; index < options.curveTracks.length; index += 1) {
    const reference = options.curveTracks[index];
    const curve = loaded.tracks[index];
    const parameter = compiled.plan.parameters.find((item) =>
      item.parameter_id === reference.parameterId
      && item.axis_id === reference.axisId);
    if (!parameter) {
      return {
        ok: false,
        reason: `material_motion_compiled_parameter_missing:${reference.parameterId}`,
      };
    }
    if (keyframesByParameter.has(parameter.parameter_id)) {
      return {
        ok: false,
        reason: `material_motion_duplicate_parameter_track:${parameter.parameter_id}`,
      };
    }
    const keyframes = compileCurveKeyframes(curve, parameter, compiled.plan);
    if (!keyframes) {
      return {
        ok: false,
        reason: `material_motion_curve_compile_failed:${parameter.parameter_id}`,
      };
    }
    keyframesByParameter.set(parameter.parameter_id, keyframes);
  }

  const candidatePlan: MotionPlanPayload = {
    ...compiled.plan,
    parameters: compiled.plan.parameters.map((parameter) => {
      const keyframes = keyframesByParameter.get(parameter.parameter_id);
      return keyframes ? { ...parameter, keyframes } : parameter;
    }),
  };
  const parsed = parseSemanticParameterPlan(candidatePlan);
  return parsed.ok
    ? { ok: true, plan: parsed.value }
    : { ok: false, reason: `material_motion_plan_invalid:${parsed.reason}` };
}

function compileCurveKeyframes(
  curve: SampledMaterialMotionCurve,
  parameter: MotionPlanPayload["parameters"][number],
  plan: MotionPlanPayload,
): NonNullable<MotionPlanPayload["parameters"][number]["keyframes"]> | null {
  const activationAtMs = parameter.activation_at_ms;
  const releaseAtMs = plan.timing.duration_ms - plan.timing.blend_out_ms;
  const activeDurationMs = releaseAtMs - activationAtMs;
  const targetDelta = parameter.target_value - parameter.neutral_target_value;
  if (
    curve.durationMs <= 0
    || curve.samples.length < 2
    || activeDurationMs < 1
    || Math.abs(targetDelta) < 0.000001
  ) {
    return null;
  }

  const sourceStartValue = curve.samples[0].value;
  let peakDelta = 0;
  const activeStartMs = curve.durationMs * curve.activeWindow.startRatio;
  const activeEndMs = curve.durationMs * curve.activeWindow.endRatio;
  const activeValues = [
    sampleCurveAt(curve.samples, activeStartMs),
    ...curve.samples
      .filter((sample) => sample.atMs >= activeStartMs && sample.atMs <= activeEndMs)
      .map((sample) => sample.value),
    sampleCurveAt(curve.samples, (activeStartMs + activeEndMs) / 2),
    sampleCurveAt(curve.samples, activeEndMs),
  ];
  for (const value of activeValues) {
    const delta = value - sourceStartValue;
    if (Math.abs(delta) > Math.abs(peakDelta)) {
      peakDelta = delta;
    }
  }
  if (Math.abs(peakDelta) < 0.000001) return null;

  const sampleCount = Math.max(
    2,
    Math.min(
      Math.ceil(activeDurationMs / 1000 * MATERIAL_CURVE_SAMPLE_RATE) + 1,
      MAX_MATERIAL_CURVE_KEYFRAMES,
    ),
  );
  const samples = Array.from({ length: sampleCount }, (_, index) => {
    const ratio = index / (sampleCount - 1);
    const sourceAtMs = curve.durationMs * ratio;
    const sourceValue = sampleCurveAt(curve.samples, sourceAtMs);
    const normalizedDelta = clamp((sourceValue - sourceStartValue) / peakDelta, -1, 1);
    return {
      atMs: activationAtMs + Math.round(activeDurationMs * ratio),
      value: parameter.neutral_target_value + normalizedDelta * targetDelta,
    };
  });
  const keyframes: NonNullable<MotionPlanPayload["parameters"][number]["keyframes"]> = [
    {
      at_ms: activationAtMs,
      transition_ms: 0,
      target_value: parameter.neutral_target_value,
    },
  ];

  for (let index = 1; index < samples.length; index += 1) {
    const previous = samples[index - 1];
    const current = samples[index];
    keyframes.push({
      at_ms: previous.atMs,
      transition_ms: current.atMs - previous.atMs,
      target_value: current.value,
    });
  }
  return keyframes;
}

function sampleCurveAt(
  samples: SampledMaterialMotionCurve["samples"],
  atMs: number,
): number {
  if (atMs <= samples[0].atMs) return samples[0].value;
  for (let index = 1; index < samples.length; index += 1) {
    const previous = samples[index - 1];
    const next = samples[index];
    if (atMs > next.atMs) continue;
    const durationMs = next.atMs - previous.atMs;
    if (durationMs <= 0) return next.value;
    const ratio = (atMs - previous.atMs) / durationMs;
    return previous.value + (next.value - previous.value) * ratio;
  }
  return samples[samples.length - 1].value;
}

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.max(minimum, Math.min(maximum, value));
}
