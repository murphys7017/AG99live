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
} from "../../types/compiledSemanticMotion.js";
import type {
  CompileOptions,
  CompileSemanticMotionResult,
} from "./contracts.js";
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
  const poses = intent.motion_steps.flatMap((step) => {
    const window = step.ms === undefined ? undefined : { startMs: elapsedMs, durationMs: step.ms };
    elapsedMs += step.ms ?? 0;
    return window && !Object.keys(step.axis_values).length ? [] : [{ step, window }];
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
  if (elapsedMs) {
    // Release ownership after the last requested beat. A short fade hands a
    // non-neutral final pose back to idle without moving its keyframe earlier.
    const releaseMs = Math.min(120, MAX_MOTION_DURATION_MS - elapsedMs);
    const duration = Math.max(MIN_MOTION_DURATION_MS, elapsedMs + releaseMs);
    first.context.state.timing = {
      resolvedDurationMs: duration,
      timingSource: "hint",
      timing: {
        duration_ms: duration,
        blend_in_ms: 0,
        hold_ms: duration - releaseMs,
        blend_out_ms: releaseMs,
      },
    };
  }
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
        window: poses[index].window,
        axes: step.axes,
        diagnostics: step.diagnostics,
      })),
    }),
  };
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
