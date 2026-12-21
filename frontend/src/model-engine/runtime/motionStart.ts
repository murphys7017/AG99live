import { resolveCatalogResource } from "./resourceCatalog.js";
import { normalizeModelEngineSettings } from "../settings.js";
import type { NormalizedMotionPayload } from "../../types/motion.js";
import {
  MOTION_BUILD_ID,
  SEMANTIC_MOTION_TRANSFORM_VERSION,
  type CompileDiagnostics,
} from "../../types/compiledSemanticMotion.js";
import type {
  MotionResourcePayload,
  ModelSummary,
  MotionPlanPayload,
  SemanticMotionIntent,
} from "../../types/protocol.js";
import type {
  MotionPlaybackStartResult,
} from "../../types/live2d-runtime.d.ts";
import { parseSemanticParameterPlan } from "../planParser.js";
import type {
  ModelEnginePlanStartedEvent,
  MotionRuntimeStateController,
  MotionStartDependencies,
} from "./contracts.js";
import type { StartPayloadContext } from "./motionRuntimeScheduler.js";
export interface PreparedMotionResourcePayload {
  modelPath: string;
  profileId: string;
  profileRevision: number;
  profileSourceHash: string;
  resourceId: string;
  motion: MotionResourcePayload;
  diagnostics: CompileDiagnostics;
  intent: SemanticMotionIntent;
}

const MOTION_PLAYER_RUN_ID_MISSING = "motion_player_started_without_run_id";

function normalizeMotionRunId(runId: string): string | null {
  const normalized = typeof runId === "string" ? runId.trim() : "";
  return normalized || null;
}

function rejectMotionStartWithoutRunId(
  state: MotionRuntimeStateController,
  diagnostics: CompileDiagnostics | null,
): false {
  state.setLastCompileReason(MOTION_PLAYER_RUN_ID_MISSING);
  state.setState("failed", MOTION_PLAYER_RUN_ID_MISSING, diagnostics);
  state.pushHistory("error", `动作播放失败：${MOTION_PLAYER_RUN_ID_MISSING}`);
  return false;
}

export function startNormalizedMotionPayload(
  payload: NormalizedMotionPayload,
  context: StartPayloadContext,
  dependencies: MotionStartDependencies,
  state: MotionRuntimeStateController,
): boolean {
  state.setLastStartReason(context.startReason);
  console.info("[ModelEngine] starting motion payload.", {
    kind: payload.kind,
    messageId: context.messageId,
    turnId: context.turnId,
    playbackTurnId: context.playbackTurnId,
    playbackOrigin: context.playbackOrigin,
    startReason: context.startReason,
    queuedDelayMs: context.queuedDelayMs,
    timelineMode: context.playbackClock?.source ?? null,
    timelinePhase: context.playbackClock?.phase ?? null,
    timelineId: context.playbackClock?.timelineId ?? null,
  });

  if (payload.kind !== "semantic_intent" || !isMotionResourceIntent(payload.intent)) {
    const reason = "motion_requires_adapter_compiled_parameter_plan";
    state.setLastCompileReason(reason);
    state.setLastCompileDiagnostics(null);
    state.setState("failed", reason, null);
    state.pushHistory("error", `动作启动失败：${reason}`);
    return false;
  }
  const prepared = prepareMotionResourcePayload(
    payload.intent,
    context,
    dependencies,
    state,
  );
  return prepared
    ? startMotionResourcePayload(prepared, context, dependencies, state)
    : false;
}

export function startParameterPlanPayload(
  value: MotionPlanPayload,
  context: StartPayloadContext,
  dependencies: MotionStartDependencies,
  state: MotionRuntimeStateController,
): boolean {
  state.setLastStartReason(context.startReason);
  const parsed = parseSemanticParameterPlan(value);
  if (!parsed.ok) {
    const reason = `parameter_plan_invalid:${parsed.reason}`;
    state.setLastCompileReason(reason);
    state.setLastCompileDiagnostics(null);
    state.setState("failed", reason, null);
    state.pushHistory("error", `动作计划无效：${reason}`);
    return false;
  }

  const selectedModel = dependencies.getSelectedModel();
  if (!selectedModel) {
    state.setLastCompileReason("missing_selected_model");
    state.setLastCompileDiagnostics(null);
    state.setState("failed", "动作计划无法执行：当前未选中模型。", null);
    state.pushHistory("error", "动作计划无法执行：当前未选中模型。");
    return false;
  }
  const profile = selectedModel.semantic_axis_profile;
  if (
    !profile
    || parsed.value.model_id !== profile.model_id
    || parsed.value.profile_id !== profile.profile_id
    || parsed.value.profile_revision !== profile.revision
  ) {
    const reason = "parameter_plan_profile_identity_mismatch";
    state.setLastCompileReason(reason);
    state.setLastCompileDiagnostics(null);
    state.setState("failed", reason, null);
    state.pushHistory("error", `动作计划无法执行：${reason}`);
    return false;
  }

  let notifiedStarted = false;
  const startResult = dependencies.playPlan(
    parsed.value,
    selectedModel,
    {
      playbackClockReader: context.playbackClockReader,
      requiresPlaybackClock: context.playbackOrigin === "conversation",
      onStarted: (plan, runId) => {
        const normalizedRunId = normalizeMotionRunId(runId);
        if (!normalizedRunId) return;
        notifiedStarted = true;
        dependencies.onPlanStarted({
          plan,
          model: selectedModel,
          messageId: context.messageId,
          turnId: context.turnId,
          playbackTurnId: context.playbackTurnId,
          playbackOrigin: context.playbackOrigin,
          startReason: context.startReason,
          motionSource: context.motionSource,
          queuedDelayMs: context.queuedDelayMs,
          payloadKind: "parameter_plan",
          executionKind: "parameter_plan",
          diagnostics: null,
          semanticMotion: null,
          playerMessage: buildSuccessMessage(context, dependencies),
          runId: normalizedRunId,
        });
      },
    },
  );
  if (startResult.status === "rejected") {
    const reason = startResult.reason.trim() || "parameter_plan_start_rejected";
    state.setLastCompileReason(reason);
    state.setLastCompileDiagnostics(null);
    state.setState("failed", reason, null);
    state.pushHistory("error", `动作计划执行失败：${reason}`);
    return false;
  }
  if (!notifiedStarted) {
    return rejectMotionStartWithoutRunId(state, null);
  }

  const successMessage = buildSuccessMessage(context, dependencies);
  state.setLastCompileReason("");
  state.setLastCompileDiagnostics(null);
  state.setState("playing", successMessage, null);
  state.pushHistory("system", `动作计划执行中（${successMessage}）。`);
  return true;
}

function prepareMotionResourcePayload(
  intent: SemanticMotionIntent,
  context: StartPayloadContext,
  dependencies: MotionStartDependencies,
  state: MotionRuntimeStateController,
): PreparedMotionResourcePayload | null {
  const selectedModel = dependencies.getSelectedModel();
  if (!selectedModel) {
    state.setLastCompileReason("missing_selected_model");
    state.setLastCompileDiagnostics(null);
    state.setState("failed", "完整动作资源无法播放：当前未选中模型。", null);
    state.pushHistory("error", "完整动作资源无法播放：当前未选中模型。");
    return null;
  }
  const modelPath = selectedModel.model_path.trim();
  const resourceId = intent.motion_resource_id?.trim();
  if (!resourceId) {
    throw new Error("motion_resource_preparation_requires_resource_id");
  }
  state.setState("compiling", "正在验证完整动作资源...", null);
  const settings = normalizeModelEngineSettings(dependencies.getSettings());
  const baseDiagnostics: CompileDiagnostics = {
    usedActionLibrary: false,
    compiledParameterCount: 0,
    timingSource: "default",
    resolvedMode: intent.mode,
    speechActive: false,
    source: context.startReason,
    intensityApplied: false,
    motionIntensityScale: settings.motionIntensityScale,
    warnings: [],
  };
  const profile = selectedModel.semantic_axis_profile;
  if (
    !profile
    || profile.profile_id !== intent.profile_id
    || profile.revision !== intent.profile_revision
    || profile.model_id !== intent.model_id
  ) {
    return failMotionResourcePreparation(
      "motion_resource_semantic_profile_identity_mismatch",
      baseDiagnostics,
      intent,
      selectedModel,
      context,
      dependencies,
      state,
    );
  }
  const resolved = resolveCatalogResource(selectedModel, resourceId, "motion");
  if (!resolved.ok || resolved.resource.resourceType !== "motion") {
    return failMotionResourcePreparation(
      resolved.ok ? "motion_resource_resolution_invalid" : resolved.reason,
      baseDiagnostics,
      intent,
      selectedModel,
      context,
      dependencies,
      state,
    );
  }
  const diagnostics: CompileDiagnostics = {
    ...baseDiagnostics,
    transformTrace: {
      transformVersion: SEMANTIC_MOTION_TRANSFORM_VERSION,
      motionBuildId: MOTION_BUILD_ID,
      profileRevision: profile.revision,
      profileHash: profile.source_hash,
      rawAxes: {},
      motionResourceId: resourceId,
      resolvedResource: {
        resourceId: resolved.resource.resourceId,
        resourceType: "motion",
        parameterIds: [],
      },
      resolvedAxes: {},
      derivedAxes: {},
      constrainedAxes: {},
      relationAdjustments: [],
      relationEvaluations: [],
      compiledParameters: [],
    },
  };
  state.setLastCompileReason("");
  state.setLastCompileDiagnostics(diagnostics);
  state.setState("pending", "完整动作资源已准备，等待音频起播。", diagnostics);
  return {
    modelPath,
    profileId: profile.profile_id,
    profileRevision: profile.revision,
    profileSourceHash: profile.source_hash,
    resourceId: resolved.resource.resourceId,
    motion: resolved.resource.motion,
    diagnostics,
    intent,
  };
}

function failMotionResourcePreparation(
  reason: string,
  diagnostics: CompileDiagnostics,
  intent: SemanticMotionIntent,
  model: ModelSummary,
  context: StartPayloadContext,
  dependencies: MotionStartDependencies,
  state: MotionRuntimeStateController,
): null {
  state.setLastCompileReason(reason);
  state.setLastCompileDiagnostics(diagnostics);
  state.setState("failed", `完整动作资源验证失败：${reason}`, diagnostics);
  state.pushHistory("error", `完整动作资源验证失败：${reason}`);
  dependencies.onCompileFailed?.({
    model,
    messageId: context.messageId,
    turnId: context.turnId,
    playbackTurnId: context.playbackTurnId,
    playbackOrigin: context.playbackOrigin,
    startReason: context.startReason,
    queuedDelayMs: context.queuedDelayMs,
    payloadKind: "semantic_intent",
    intent,
    reason,
    diagnostics,
    feedback: {
      code: reason,
      message: reason,
      fields: ["motion_resource_id"],
    },
  });
  return null;
}

function isMotionResourceIntent(
  intent: SemanticMotionIntent,
): intent is Extract<SemanticMotionIntent, { motion_resource_id: string }> {
  return typeof intent.motion_resource_id === "string"
    && intent.motion_resource_id.trim().length > 0;
}

interface MotionResourceExecutionOptions {
  motion: MotionResourcePayload;
  selectedModel: ModelSummary | null;
  context: StartPayloadContext;
  dependencies: MotionStartDependencies;
  state: MotionRuntimeStateController;
  diagnostics: CompileDiagnostics | null;
  failureMessage: string;
  startedHistory: (successMessage: string) => string;
  buildStartedEvent: (
    runId: string,
    playerMessage: string,
  ) => ModelEnginePlanStartedEvent;
}

function startMotionResourceExecution(
  options: MotionResourceExecutionOptions,
): boolean {
  const {
    motion,
    selectedModel,
    context,
    dependencies,
    state,
    diagnostics,
  } = options;
  let notifiedStarted = false;

  console.info("[ModelEngine] motion resource execution requested.", {
    motionId: motion.motion_id,
    group: motion.group,
    index: motion.index,
    file: motion.file,
    durationMs: motion.duration_ms,
    priority: motion.priority,
    messageId: context.messageId,
    turnId: context.turnId,
    startReason: context.startReason,
    timeline: context.playbackClock,
    clockReaderAvailable: context.playbackClockReader !== null
      && context.playbackClockReader !== undefined,
  });

  const startResult: MotionPlaybackStartResult = dependencies.playMotionResource(
    motion,
    selectedModel,
    {
      playbackClockReader: context.playbackClockReader,
      requiresPlaybackClock: context.playbackOrigin === "conversation",
      onStarted: (_motion, runId) => {
        const normalizedRunId = normalizeMotionRunId(runId);
        if (!normalizedRunId) {
          return;
        }
        notifiedStarted = true;
        const successMessage = buildSuccessMessage(context, dependencies);
        state.setState("playing", successMessage, diagnostics);
        state.pushHistory("system", options.startedHistory(successMessage));
        dependencies.onPlanStarted(
          options.buildStartedEvent(normalizedRunId, successMessage),
        );
      },
    },
  );

  if (startResult.status === "rejected") {
    const failureReason = startResult.reason.trim()
      || dependencies.getPlayerMessage?.()
      || options.failureMessage;
    state.setLastCompileReason(failureReason);
    state.setState("failed", failureReason, diagnostics);
    state.pushHistory("error", `动作播放失败：${failureReason}`);
    console.error("[ModelEngine] motion resource execution rejected.", {
      motionId: motion.motion_id,
      group: motion.group,
      index: motion.index,
      messageId: context.messageId,
      turnId: context.turnId,
      startReason: context.startReason,
      failureReason,
    });
    return false;
  }

  const runId = normalizeMotionRunId(startResult.runId);
  if (!runId) {
    console.error("[ModelEngine] motion resource execution returned no run id.", {
      motionId: motion.motion_id,
      messageId: context.messageId,
      turnId: context.turnId,
    });
    return rejectMotionStartWithoutRunId(state, diagnostics);
  }
  if (!notifiedStarted) {
    console.error("[ModelEngine] motion resource execution started without lifecycle callback.", {
      motionId: motion.motion_id,
      runId,
      messageId: context.messageId,
      turnId: context.turnId,
    });
    return rejectMotionStartWithoutRunId(state, diagnostics);
  }
  console.info("[ModelEngine] motion resource execution accepted.", {
    motionId: motion.motion_id,
    runId,
    messageId: context.messageId,
    turnId: context.turnId,
    startReason: context.startReason,
  });
  return true;
}

function startMotionResourcePayload(
  prepared: PreparedMotionResourcePayload,
  context: StartPayloadContext,
  dependencies: MotionStartDependencies,
  state: MotionRuntimeStateController,
): boolean {
  const selectedModel = dependencies.getSelectedModel();
  return startMotionResourceExecution({
    motion: prepared.motion,
    selectedModel,
    context,
    dependencies,
    state,
    diagnostics: prepared.diagnostics,
    failureMessage: `完整动作资源执行失败：${prepared.resourceId}`,
    startedHistory: (successMessage) =>
      `完整动作资源执行中（${successMessage}）。`,
    buildStartedEvent: (runId, playerMessage) => ({
      intent: prepared.intent,
      motion: prepared.motion,
      model: selectedModel,
      messageId: context.messageId,
      turnId: context.turnId,
      playbackTurnId: context.playbackTurnId,
      playbackOrigin: context.playbackOrigin,
      startReason: context.startReason,
      motionSource: context.motionSource,
      queuedDelayMs: context.queuedDelayMs,
      payloadKind: "semantic_intent",
      executionKind: "motion_resource",
      diagnostics: prepared.diagnostics,
      playerMessage,
      runId,
    }),
  });
}

function buildSuccessMessage(
  context: StartPayloadContext,
  dependencies: MotionStartDependencies,
): string {
  return dependencies.getPlayerMessage?.()
    || `动作计划执行中（启动延迟 ${context.queuedDelayMs}ms）。`;
}
