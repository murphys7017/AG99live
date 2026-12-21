import type {
  MotionPlanPayload,
  SystemMotionRuntimeContextPayload,
} from "../../types/protocol.js";
import type { SemanticAxisProfile } from "../../types/semantic-axis-profile.js";
import { SCHEMA_MOTION_RUNTIME_CONTEXT_V1 } from "../../types/protocolSchema.generated.js";

const ACTIVE_AXIS_THRESHOLD = 0.08;

export function mergeContinuityHandoff(
  previousPlan: MotionPlanPayload,
  nextPlan: MotionPlanPayload,
): MotionPlanPayload {
  if (
    previousPlan.profile_id !== nextPlan.profile_id
    || previousPlan.profile_revision !== nextPlan.profile_revision
    || previousPlan.model_id !== nextPlan.model_id
  ) {
    return nextPlan;
  }
  const owned = new Set(nextPlan.parameters.map((parameter) => parameter.parameter_id));
  const release = previousPlan.parameters
    .filter((parameter) => !owned.has(parameter.parameter_id))
    .map((parameter) => {
      const { keyframes, modulation, input_value, ...binding } = parameter;
      return {
        ...binding,
        source: "continuity" as const,
        activation_at_ms: 0,
        target_value: parameter.neutral_target_value,
        dynamics: {
          ...parameter.dynamics,
          max_speech_offset: 0,
        },
      };
    });
  if (release.length === 0) {
    return nextPlan;
  }
  return {
    ...nextPlan,
    parameters: [...nextPlan.parameters, ...release],
    diagnostics: {
      ...nextPlan.diagnostics,
      warnings: [
        ...(nextPlan.diagnostics?.warnings ?? []),
        `continuity_release_handoff:${release.length}`,
      ],
    },
  };
}

export function createMotionRuntimeContext(
  profile: SemanticAxisProfile,
  revision: number,
  plan?: MotionPlanPayload,
): SystemMotionRuntimeContextPayload | null {
  if (!Number.isSafeInteger(revision) || revision < 1) return null;
  if (plan && (
    plan.model_id !== profile.model_id
    || plan.profile_id !== profile.profile_id
    || plan.profile_revision !== profile.revision
  )) {
    return null;
  }

  const neutralByAxis = new Map(
    profile.axes.map((axis) => [axis.id, axis.neutral]),
  );
  const lastPlanAxes: Record<string, "negative" | "positive"> = {};
  for (const parameter of plan?.parameters ?? []) {
    const inputValue = parameter.input_value;
    if (
      parameter.source === "continuity"
      || typeof inputValue !== "number"
      || !Number.isFinite(inputValue)
    ) {
      continue;
    }
    const neutral = neutralByAxis.get(parameter.axis_id);
    if (neutral === undefined) continue;
    const delta = inputValue - neutral;
    if (delta > ACTIVE_AXIS_THRESHOLD) {
      lastPlanAxes[parameter.axis_id] = "positive";
    } else if (delta < -ACTIVE_AXIS_THRESHOLD) {
      lastPlanAxes[parameter.axis_id] = "negative";
    }
  }

  return {
    schema_version: SCHEMA_MOTION_RUNTIME_CONTEXT_V1,
    revision,
    model_id: profile.model_id,
    profile_id: profile.profile_id,
    profile_revision: profile.revision,
    last_plan_axes: lastPlanAxes,
  };
}
