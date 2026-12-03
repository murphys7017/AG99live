import type { SemanticMotionIntent } from "../../../types/protocol.js";
import type { SemanticAxisDefinition } from "../../../types/semantic-axis-profile.js";
import type {
  MotionCompileContext,
  MotionCompileStage,
  MotionStageResult,
} from "../compileContext.js";
import { refreshAllAxisValues, replaceControlledAxisValues } from "../compileContext.js";
import { resolveStructuralSemanticGroup } from "../semanticGroupTaxonomy.js";

// Reads:
// - context.intent.mode
// - context.options.source
// - context.options.expressionIntensity
// - context.settings.motionIntensityScale
// - context.state.axisById
// - context.state.controlledValues
// - context.state.warnings
//
// Writes:
// - context.state.controlledValues
// - context.state.expressionIntensityMinimumValues
// - context.state.expressionIntensityAxes
// - context.state.warnings
//
// Does not own:
// - semantic relation propagation
// - mode resolution
// - timing
// - parameter generation
export const intensityStage: MotionCompileStage = {
  id: "intensity",
  run: runIntensityStage,
};

export function runIntensityStage(
  context: MotionCompileContext,
): MotionStageResult {
  const nextControlledValues = { ...context.state.controlledValues };
  const expressionIntensity = context.options.expressionIntensity;
  context.state.expressionIntensity = expressionIntensity ?? null;
  context.state.expressionIntensityMinimumValues = {};
  context.state.expressionIntensityAxes = [];

  for (const [axisId, rawValue] of Object.entries(context.state.controlledValues)) {
    const axis = context.state.axisById.get(axisId);
    if (!axis) {
      continue;
    }

    const candidateValue = applySemanticIntensity(
      rawValue,
      axis,
      context.intent.mode,
      context.options.source,
      context.settings.motionIntensityScale,
    );
    let resolvedValue = candidateValue;
    if (
      expressionIntensity
      && expressionIntensity.level > 0
      && context.intent.mode === "expressive"
      && resolveStructuralSemanticGroup(axis.semantic_group) === "face"
      && (axis.control_role === "primary" || axis.control_role === "hint")
      && Math.abs(rawValue - axis.neutral) > 0.0001
    ) {
      const direction = rawValue > axis.neutral ? 1 : -1;
      const endpoint = clamp(
        direction > 0 ? axis.strong_range[1] : axis.strong_range[0],
        axis.value_range[0],
        axis.value_range[1],
      );
      const availableTravel = Math.abs(endpoint - axis.neutral);
      const travelPercent = axis.control_role === "primary"
        ? expressionIntensity.primaryTravelPercent
        : expressionIntensity.secondaryTravelPercent;
      const minimumTravel = availableTravel * travelPercent / 100;
      if (minimumTravel > 0 && (endpoint - axis.neutral) * direction > 0) {
        const minimumValue = axis.neutral + direction * minimumTravel;
        resolvedValue = direction > 0
          ? Math.max(candidateValue, minimumValue)
          : Math.min(candidateValue, minimumValue);
        resolvedValue = clamp(
          resolvedValue,
          axis.value_range[0],
          axis.value_range[1],
        );
        context.state.expressionIntensityMinimumValues[axisId] = minimumValue;
        context.state.expressionIntensityAxes.push({
          axisId,
          controlRole: axis.control_role,
          direction: direction > 0 ? "positive" : "negative",
          inputValue: rawValue,
          candidateValue,
          minimumTravelPercent: travelPercent,
          minimumTravel,
        });
      }
    }
    nextControlledValues[axisId] = resolvedValue;
    if (nextControlledValues[axisId] !== rawValue) {
      context.baseDiagnostics.intensityApplied = true;
    }
  }

  replaceControlledAxisValues(context.state, nextControlledValues);
  refreshAllAxisValues(context.state);

  return { ok: true };
}

function applySemanticIntensity(
  value: number,
  axis: SemanticAxisDefinition,
  mode: SemanticMotionIntent["mode"],
  source: string | undefined,
  motionIntensityScale: number,
): number {
  const shouldApplyScale = mode === "expressive" || source === "idle_motion";
  if (!shouldApplyScale) {
    return value;
  }

  // The relation graph applies profile constraints after this scale and
  // preserves the expression tier's directional minimum for selected face axes.
  return axis.neutral + (value - axis.neutral) * motionIntensityScale;
}

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}
