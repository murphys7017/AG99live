import { MAX_MOTION_DURATION_MS, MIN_MOTION_DURATION_MS } from "../constants.js";
import { semanticStages } from "./stages.js";
import type {
  NormalizedSemanticMotionIntentV4,
  SemanticMotionIntent,
} from "../../types/protocol.js";
import { SCHEMA_MOTION_INTENT_V4 } from "../../types/protocol.js";
import { normalizeModelEngineSettings } from "../settings.js";
import {
  createInitialCompileState,
  type MotionCompileContext,
} from "./compileContext.js";
import type {
  CompileDiagnostics,
  CompiledSemanticAxis,
  CompiledSemanticMotion,
  MotionTimingResolution,
} from "../../types/compiledSemanticMotion.js";
import type {
  CompileOptions,
  CompileSemanticMotionResult,
} from "./contracts.js";
import type { SemanticAxisDefinition } from "../../types/semantic-axis-profile.js";
import {
  buildBaseCompileDiagnostics,
  finalizeCompileDiagnostics,
} from "./diagnostics.js";
import { runCompilePipeline } from "./pipeline.js";

type CompileSemanticPoseContextResult =
  | {
    ok: true;
    context: MotionCompileContext;
    axes: CompiledSemanticAxis[];
    diagnostics: CompileDiagnostics;
  }
  | Extract<CompileSemanticMotionResult, { ok: false }>;

const NEUTRAL_SEQUENCE_TRAVEL_EPSILON = 0.01;
const MIN_NON_NEUTRAL_SEQUENCE_RELEASE_MS = 360;
const MAX_SEQUENCE_RELEASE_MS = 1000;
const MIN_SEQUENCE_HOLD_MS = 120;

export function compileSemanticMotion(
  intent: SemanticMotionIntent,
  options: CompileOptions,
): CompileSemanticMotionResult {
  if (
    intent.schema_version === SCHEMA_MOTION_INTENT_V4
    && Array.isArray(intent.motion_steps)
  ) {
    return compileSemanticSequence(
      intent as NormalizedSemanticMotionIntentV4 & {
        motion_steps: NonNullable<NormalizedSemanticMotionIntentV4["motion_steps"]>;
      },
      options,
    );
  }
  const compiled = compileSemanticPoseContext(intent, options);
  if (!compiled.ok) {
    return compiled;
  }
  return {
    ok: true,
    reason: "",
    motion: buildMotionBase(compiled.context, compiled.diagnostics, {
      kind: "pose",
      axes: compiled.axes,
    }),
  };
}

function compileSemanticSequence(
  intent: NormalizedSemanticMotionIntentV4 & {
    motion_steps: NonNullable<NormalizedSemanticMotionIntentV4["motion_steps"]>;
  },
  options: CompileOptions,
): CompileSemanticMotionResult {
  let elapsedMs = 0;
  const poses = intent.motion_steps.flatMap((step, stepIndex) => {
    const window = step.ms === undefined ? undefined : { startMs: elapsedMs, durationMs: step.ms };
    elapsedMs += step.ms ?? 0;
    return window && !Object.keys(step.axis_values).length
      ? []
      : [{ step, stepIndex, window }];
  });
  if (!poses.length) {
    return {
      ok: false,
      motion: null,
      reason: "expression_hold",
      diagnostics: buildBaseCompileDiagnostics(options, normalizeModelEngineSettings(options.settings)),
      feedback: { code: "expression_hold", message: "expression_hold", fields: [] },
    };
  }
  const compiledSteps = poses.map(({ step }) =>
    compileSemanticPoseContext(
      {
        ...intent,
        axis_values: step.axis_values,
        motion_steps: undefined,
      } as NormalizedSemanticMotionIntentV4,
      { ...options, allowNeutralAxisPose: true },
    ),
  );
  const failedStepIndex = compiledSteps.findIndex((step) => !step.ok);
  if (failedStepIndex >= 0) {
    const failed = compiledSteps[failedStepIndex];
    if (failed.ok) {
      throw new Error("semantic_sequence_failure_resolution_invalid");
    }
    return {
      ...failed,
      reason: `semantic_sequence_step_failed:${failedStepIndex}:${failed.reason}`,
      feedback: {
        ...failed.feedback,
        code: `semantic_sequence_step_failed:${failedStepIndex}`,
      },
    };
  }

  const successfulSteps = compiledSteps.filter(
    (step): step is Extract<typeof step, { ok: true }> => step.ok,
  );
  const signatures = elapsedMs ? [] : successfulSteps.map((step) =>
    JSON.stringify(step.axes.map((axis) => [axis.axisId, axis.value])),
  );
  if (!elapsedMs && successfulSteps.length > 1 && signatures.every((signature) => signature === signatures[0])) {
    return failSemanticCompile(
      "semantic_sequence_has_no_transition",
      successfulSteps[0].context,
    );
  }

  const first = successfulSteps[0];
  const finalAxes = resolveFinalSequenceAxes(successfulSteps);
  const requestedReleaseMs = resolveSequenceReleaseMs(
    finalAxes,
    first.context.state.axisById,
  );
  const sequenceTiming = elapsedMs
    ? resolveTimedSequenceTiming(elapsedMs, requestedReleaseMs)
    : resolveWeightedSequenceTiming(first.context.state.timing!, requestedReleaseMs);
  const { actionDurationMs, ...timingResolution } = sequenceTiming;
  first.context.state.timing = timingResolution;
  const timedStepWindows = elapsedMs > actionDurationMs
    ? resolveTimedSequenceWindows(
        intent.motion_steps.map((step) => step.ms ?? 0),
        actionDurationMs,
      )
    : undefined;
  const warnings = Array.from(new Set(
    successfulSteps.flatMap((step) => step.diagnostics.warnings ?? []),
  ));
  const diagnostics: CompileDiagnostics = {
    ...first.diagnostics,
    intensityApplied: successfulSteps.some(step => step.diagnostics.intensityApplied),
    timingSource: first.context.state.timing!.timingSource,
    transformTrace: first.diagnostics.transformTrace && {
      ...first.diagnostics.transformTrace, rawMotionSteps: intent.motion_steps,
    },
    warnings: [...warnings, `semantic_sequence_compiled:${successfulSteps.length}`],
  };
  return {
    ok: true,
    reason: "",
    motion: buildMotionBase(first.context, diagnostics, {
      kind: "sequence",
      steps: successfulSteps.map((step, index) => ({
        durationWeight: poses[index].step.duration_weight ?? 1,
        window: poses[index].window
          ? timedStepWindows?.[poses[index].stepIndex] ?? poses[index].window
          : undefined,
        axes: step.axes,
        diagnostics: step.diagnostics,
      })),
    }),
  };
}

function resolveTimedSequenceTiming(
  authoredDurationMs: number,
  requestedReleaseMs: number,
): MotionTimingResolution & { actionDurationMs: number } {
  const actionDurationMs = Math.min(
    authoredDurationMs,
    MAX_MOTION_DURATION_MS - requestedReleaseMs,
  );
  const durationMs = Math.max(
    MIN_MOTION_DURATION_MS,
    actionDurationMs + requestedReleaseMs,
  );
  const releaseMs = durationMs - actionDurationMs;
  return {
    actionDurationMs,
    resolvedDurationMs: durationMs,
    timingSource: "hint",
    timing: {
      duration_ms: durationMs,
      blend_in_ms: 0,
      hold_ms: actionDurationMs,
      blend_out_ms: releaseMs,
    },
  };
}

function resolveWeightedSequenceTiming(
  baseTiming: MotionTimingResolution,
  requestedReleaseMs: number,
): MotionTimingResolution & { actionDurationMs: number } {
  const { duration_ms: durationMs, blend_in_ms: blendInMs } = baseTiming.timing;
  const releaseMs = Math.min(
    requestedReleaseMs,
    Math.max(0, durationMs - blendInMs - MIN_SEQUENCE_HOLD_MS),
  );
  return {
    ...baseTiming,
    actionDurationMs: durationMs - releaseMs,
    timing: {
      ...baseTiming.timing,
      hold_ms: durationMs - blendInMs - releaseMs,
      blend_out_ms: releaseMs,
    },
  };
}

function resolveTimedSequenceWindows(
  stepDurationsMs: readonly number[],
  targetDurationMs: number,
): Array<{ startMs: number; durationMs: number }> {
  const minimumDurationMs = stepDurationsMs.length;
  const sourceExtraDurationMs = stepDurationsMs.reduce(
    (total, durationMs) => total + durationMs - 1,
    0,
  );
  const targetExtraDurationMs = targetDurationMs - minimumDurationMs;
  const allocations = stepDurationsMs.map((durationMs, index) => {
    const exactExtraDurationMs = sourceExtraDurationMs > 0
      ? (durationMs - 1) * targetExtraDurationMs / sourceExtraDurationMs
      : targetExtraDurationMs / stepDurationsMs.length;
    const extraDurationMs = Math.floor(exactExtraDurationMs);
    return {
      index,
      durationMs: 1 + extraDurationMs,
      remainder: exactExtraDurationMs - extraDurationMs,
    };
  });
  let remainingMs = targetDurationMs
    - allocations.reduce((total, allocation) => total + allocation.durationMs, 0);
  const remainderOrder = [...allocations].sort(
    (left, right) => right.remainder - left.remainder || left.index - right.index,
  );
  for (let index = 0; remainingMs > 0; index += 1, remainingMs -= 1) {
    allocations[remainderOrder[index % remainderOrder.length].index].durationMs += 1;
  }

  let startMs = 0;
  return allocations.map(({ durationMs }) => {
    const window = { startMs, durationMs };
    startMs += durationMs;
    return window;
  });
}

function resolveFinalSequenceAxes(
  steps: readonly { axes: readonly CompiledSemanticAxis[] }[],
): CompiledSemanticAxis[] {
  const finalAxes = new Map<string, CompiledSemanticAxis>();
  for (const step of steps) {
    for (const axis of step.axes) {
      finalAxes.set(axis.axisId, axis);
    }
  }
  return [...finalAxes.values()];
}

function resolveSequenceReleaseMs(
  axes: readonly CompiledSemanticAxis[],
  axisById: ReadonlyMap<string, SemanticAxisDefinition>,
): number {
  const largestNormalizedTravel = axes.reduce((largest, compiledAxis) => {
    const axis = axisById.get(compiledAxis.axisId);
    if (!axis) {
      return largest;
    }
    const availableTravel = Math.max(
      Math.abs(axis.neutral - axis.value_range[0]),
      Math.abs(axis.value_range[1] - axis.neutral),
    );
    if (availableTravel <= 0) {
      return largest;
    }
    const normalizedTravel = Math.min(
      1,
      Math.abs(compiledAxis.value - compiledAxis.neutralValue) / availableTravel,
    );
    return Math.max(largest, normalizedTravel);
  }, 0);

  if (largestNormalizedTravel <= NEUTRAL_SEQUENCE_TRAVEL_EPSILON) {
    return 120;
  }
  return Math.round(
    MIN_NON_NEUTRAL_SEQUENCE_RELEASE_MS
    + (MAX_SEQUENCE_RELEASE_MS - MIN_NON_NEUTRAL_SEQUENCE_RELEASE_MS)
      * Math.sqrt(largestNormalizedTravel),
  );
}

function compileSemanticPoseContext(
  intent: SemanticMotionIntent,
  options: CompileOptions,
): CompileSemanticPoseContextResult {
  const settings = normalizeModelEngineSettings(options.settings);
  const context: MotionCompileContext = {
    intent,
    options,
    settings,
    baseDiagnostics: buildBaseCompileDiagnostics(options, settings),
    state: createInitialCompileState(),
  };
  context.state.warnings.push(...(options.runtimeWarnings ?? []));

  const pipelineResult = runCompilePipeline(context, semanticStages);
  if (!pipelineResult.ok) {
    return failSemanticCompile(pipelineResult.reason, context, pipelineResult.stageId);
  }
  const profile = context.state.profile;
  if (!profile || !context.state.timing) {
    return failSemanticCompile("semantic_compile_missing_required_state", context);
  }

  const axes = Object.entries(context.state.allAxisValues)
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([axisId, value]): CompiledSemanticAxis => {
      const axis = context.state.axisById.get(axisId);
      const source = context.state.axisValueSources[axisId];
      if (!axis || !source) {
        throw new Error(`semantic_compile_axis_state_missing:${axisId}`);
      }
      if (source !== "semantic_axis" && source !== "relation_graph") {
        throw new Error(`semantic_compile_axis_source_invalid:${axisId}:${source}`);
      }
      const minimumExpressionValue =
        context.state.expressionIntensityMinimumValues[axisId];
      return {
        axisId,
        value,
        neutralValue: axis.neutral,
        source,
        ...(minimumExpressionValue === undefined
          ? {}
          : {
              minimumExpressionTravel: Math.abs(
                minimumExpressionValue - axis.neutral,
              ),
            }),
      };
    });
  if (axes.length === 0 && options.speechActive !== true) {
    return failSemanticCompile("semantic_compile_axes_empty", context);
  }
  return {
    ok: true,
    context,
    axes,
    diagnostics: finalizeCompileDiagnostics(context),
  };
}

function buildMotionBase(
  context: MotionCompileContext,
  diagnostics: CompileDiagnostics,
  payload:
    | Pick<Extract<CompiledSemanticMotion, { kind: "pose" }>, "kind" | "axes">
    | Pick<Extract<CompiledSemanticMotion, { kind: "sequence" }>, "kind" | "steps">,
): CompiledSemanticMotion {
  const profile = context.state.profile;
  const timing = context.state.timing;
  if (!profile || !timing) {
    throw new Error("semantic_compile_missing_required_state");
  }
  const base = {
    schemaVersion: "engine.compiled_semantic_motion.v1" as const,
    profileId: profile.profile_id,
    profileRevision: profile.revision,
    modelId: profile.model_id,
    mode: context.state.resolvedMode,
    emotionLabel: context.intent.emotion_label,
    intentTags: [...(context.intent.intent_tags ?? [])],
    performanceCurveHint: context.intent.performance_curve_hint,
    expressionResourceId: context.intent.schema_version === SCHEMA_MOTION_INTENT_V4
      ? context.intent.expression_resource_id
      : undefined,
    timing,
    diagnostics,
  };
  if (payload.kind === "pose") {
    return { ...base, kind: "pose", axes: payload.axes };
  }
  return { ...base, kind: "sequence", steps: payload.steps };
}

function failSemanticCompile(
  reason: string,
  context: MotionCompileContext,
  failureStage?: string,
): Extract<CompileSemanticMotionResult, { ok: false }> {
  return {
    ok: false,
    motion: null,
    reason,
    diagnostics: finalizeCompileDiagnostics(context, { failureStage }),
    feedback: {
      code: reason,
      message: reason,
      fields: [
        ...context.state.invalidAxes,
        ...context.state.forbiddenAxes,
      ],
    },
  };
}
