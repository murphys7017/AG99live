import { reactive, readonly } from "vue";
import {
  createMotionRuntimeScheduler,
  type StartPayloadContext,
} from "./runtime/motionRuntimeScheduler.js";
import {
  InboundPayloadContext,
  MotionPlaybackClockReader,
} from "./contracts.js";
import type {
  NormalizedMotionPayload,
  OutputSegmentMotionExecutionPayload,
} from "../types/motion.js";
import type {
  MotionPlanPayload,
  OutputSegmentSpeechCue,
} from "../types/protocol.js";
import type { IdleParameterPlanTerminalEvent } from "../types/direct-parameter-plan.js";
import type { IdleParameterPlanTerminalCallback } from "../types/live2d-runtime.d.ts";
import type {
  CompileDiagnostics,
  CompiledSemanticMotion,
} from "../types/compiledSemanticMotion.js";
import { parseSemanticParameterPlan } from "./planParser.js";
import type {
  ModelEngineDependencies,
  ModelEngineActivePlaybackRun,
  ModelEngineHistoryRole,
  ModelEnginePlaybackTerminalEvent,
  ModelEngineStatus,
  InteractionMaterialLifecycleEvent,
  MotionStartDependencies,
} from "./runtime/contracts.js";
import type {
  MotionPlaybackClockContext,
  MotionTimelinePreparationResult,
} from "./runtime/playbackClock.js";
import { normalizeTurnId } from "./normalize.js";
import {
  startParameterPlanPayload,
  startNormalizedMotionPayload,
} from "./runtime/motionStart.js";
import { buildThinkingSwayInput } from "./runtime/interactionSway.js";
import type { AmbientActionCandidate, AmbientMaterialMetadata } from "../types/ambientAction.js";
import { mergeContinuityHandoff } from "./runtime/continuityHandoff.js";
const MAX_PENDING_INTERACTION_MATERIALS = 256;
const MAX_RETIRED_INTERACTION_MATERIALS = 512;

export interface IdleMotionStartResult {
  durationMs: number;
}

interface InteractionMaterialWork {
  turnId: string;
  messageId: string;
  candidate: AmbientActionCandidate & { metadata: AmbientMaterialMetadata };
}

interface ActiveInteractionMaterialPlan {
  scopeKey: string;
  actionId: string;
  turnId: string;
}

interface ActiveInteractionMaterialSegment {
  scopeKey: string;
  turnId: string;
  messageId: string;
  playbackClockReader: MotionPlaybackClockReader | null;
}

export function useModelEngine(dependencies: ModelEngineDependencies) {
  const state = reactive({
    status: "idle" as ModelEngineStatus,
    message: "等待动作输入。",
    pendingMessageId: "",
    pendingCount: 0,
    lastCompileReason: "",
    lastCompileDiagnostics: null as CompileDiagnostics | null,
    lastStartReason: "",
  });
  let activePlaybackRun: ModelEngineActivePlaybackRun | null = null;
  const preActionBlockedTurns = new Set<string>();
  const preActionBlockedRequests = new Set<string>();
  const activePreActionRequests = new Map<string, string>();
  let activePlaybackPlan: MotionPlanPayload | null = null;
  let activePlaybackPlanRunId: string | null = null;
  let thinkingSwayTurnId: string | null = null;
  let lastThinkingTurnId: string | null = null;
  const interactionMaterialWorkByScope = new Map<string, InteractionMaterialWork>();
  const retiredInteractionMaterialScopes = new Set<string>();
  let activeInteractionMaterialPlan: ActiveInteractionMaterialPlan | null = null;
  let activeInteractionMaterialSegment: ActiveInteractionMaterialSegment | null = null;

  function setState(
    status: ModelEngineStatus,
    message: string,
    diagnostics: CompileDiagnostics | null = state.lastCompileDiagnostics,
  ): void {
    // An active run owns the public execution state. Preparation or start
    // failures from a replacement candidate remain diagnostics until that
    // candidate actually becomes the active run.
    if (activePlaybackRun && status !== "playing") {
      return;
    }
    state.status = status;
    state.message = message;
    state.lastCompileDiagnostics = diagnostics;
  }

  function pushHistory(
    role: ModelEngineHistoryRole,
    text: string,
  ): void {
    dependencies.pushHistory?.(role, text);
  }

  const motionStartDependencies: MotionStartDependencies = {
    getSelectedModel: dependencies.getSelectedModel,
    getSettings: dependencies.getSettings,
    playPlan: (plan, model, options) => {
      if (!activePlaybackPlan) {
        return dependencies.playPlan(plan, model, options);
      }
      const parsed = parseSemanticParameterPlan(plan);
      if (!parsed.ok) {
        return dependencies.playPlan(plan, model, options);
      }
      // Matching parameters transfer their current offset through the SDK;
      // append only orphaned bindings so a preempted action eases to neutral.
      return dependencies.playPlan(
        mergeContinuityHandoff(activePlaybackPlan, parsed.value),
        model,
        options,
      );
    },
    playMotionResource: (motion, model, options) => {
      return dependencies.playMotionResource(motion, model, options);
    },
    getPlayerMessage: dependencies.getPlayerMessage,
    onPlanStarted: (event) => {
      // A resource may take the foreground while a parameter plan is still
      // fading. Retain that plan for the next parameter handoff until its own
      // terminal arrives; the foreground run alone cannot identify its owner.
      if (event.executionKind === "parameter_plan") {
        activePlaybackPlan = event.plan;
        activePlaybackPlanRunId = event.runId;
      }
      if (event.playbackOrigin === "conversation") {
        handoffPreAction(event.turnId);
      }
      activePlaybackRun = {
        runId: event.runId,
        origin: event.playbackOrigin,
        turnId: normalizeTurnId(event.turnId),
        messageId: event.messageId.trim(),
        payloadKind: event.payloadKind,
      };
      releaseThinkingSway(event.turnId);
      dependencies.onPlanStarted(event);
    },
    onMotionRejected: (event) => {
      dependencies.onMotionRejected(event);
    },
    onCompileFailed: dependencies.onCompileFailed,
  };

  const runtimeStateController = {
    setState,
    setLastCompileReason: (reason: string) => {
      state.lastCompileReason = reason;
    },
    setLastCompileDiagnostics: (diagnostics: CompileDiagnostics | null) => {
      state.lastCompileDiagnostics = diagnostics;
    },
    setLastStartReason: (reason: string) => {
      state.lastStartReason = reason;
    },
    pushHistory,
  };

  const runtimeScheduler = createMotionRuntimeScheduler({
    onPendingStateChanged: (pendingCount, pendingMessageId) => {
      state.pendingCount = pendingCount;
      state.pendingMessageId = pendingMessageId;
      console.debug("[ModelEngine] pending motion state changed.", {
        pendingCount,
        pendingMessageId,
      });
    },
    onPendingStatus: (message) => {
      console.info("[ModelEngine] pending motion status.", { message });
      setState("pending", message, null);
    },
    onStartPayload: (
      payload: OutputSegmentMotionExecutionPayload,
      context: StartPayloadContext,
    ) => {
      console.info("[ModelEngine] scheduler requested motion start.", {
        kind: payload.kind,
        turnId: context.turnId,
        messageId: context.messageId,
        startReason: context.startReason,
        queuedDelayMs: context.queuedDelayMs,
        lateByMs: context.lateByMs ?? null,
        timeline: context.playbackClock,
      });
      if (payload.kind === "parameter_plan") {
        return startParameterPlanPayload(
          payload.plan,
          context,
          motionStartDependencies,
          runtimeStateController,
        );
      }
      return startNormalizedMotionPayload(
        payload,
        context,
        motionStartDependencies,
        runtimeStateController,
      );
    },
    onStartFailed: (context: StartPayloadContext) => {
      console.error("[ModelEngine] scheduler reported motion start failure.", {
        turnId: context.turnId,
        messageId: context.messageId,
        startReason: context.startReason,
        queuedDelayMs: context.queuedDelayMs,
        timeline: context.playbackClock,
      });
      if (!normalizeTurnId(context.turnId)) {
        state.lastCompileReason = context.startReason;
        setState("failed", `动作启动失败：${context.startReason}`, null);
        pushHistory("error", `动作启动失败：${context.startReason}`);
        return;
      }
      dependencies.onMotionRejected({
        turnId: normalizeTurnId(context.turnId) as string,
        messageId: context.messageId,
        reason: state.lastCompileReason || context.startReason,
      });
    },
  });

  function ingestOutputSegmentMotion(
    payload: OutputSegmentMotionExecutionPayload,
    context: InboundPayloadContext,
  ): boolean {
    const accepted = runtimeScheduler.queueInboundPayload(payload, context);
    console.info("[ModelEngine] normalized motion payload ingestion completed.", {
      kind: payload.kind,
      turnId: context.turnId,
      messageId: context.messageId,
      accepted,
      timeline: context.playbackClock,
    });
    return accepted;
  }

  function startIdleMotion(
    candidate: AmbientActionCandidate,
    onTerminal: IdleParameterPlanTerminalCallback,
  ): IdleMotionStartResult | null {
    if (activePlaybackRun || thinkingSwayTurnId || state.pendingCount > 0
      || Date.now() >= candidate.expiresAt || !matchesSelectedProfile(candidate.parameterPlan)) {
      return null;
    }
    if (!dependencies.startIdlePlan?.(
      candidate.parameterPlan, candidate.id, candidate.source, onTerminal,
    )) return null;
    return { durationMs: candidate.parameterPlan.timing.duration_ms };
  }

  function matchesSelectedProfile(plan: MotionPlanPayload): boolean {
    const profile = dependencies.getSelectedModel()?.semantic_axis_profile;
    return Boolean(profile
      && profile.model_id === plan.model_id
      && profile.profile_id === plan.profile_id
      && profile.revision === plan.profile_revision);
  }

  function releaseIdleMotion(actionId?: string, reason?: string): void {
    dependencies.releaseIdlePlan?.(actionId, reason);
  }

  function startPreAction(
    payload: MotionPlanPayload,
    turnId: string,
    requestId: string,
    expiresAt: number,
  ): boolean {
    if (
      preActionBlockedTurns.has(turnId)
      || preActionBlockedRequests.has(buildPreActionRequestKey(turnId, requestId))
      || activePlaybackRun?.origin === "manual_preview"
      || !Number.isFinite(expiresAt)
      || Date.now() >= expiresAt
    ) return false;

    const parsed = parseSemanticParameterPlan(payload);
    if (!parsed.ok) {
      state.lastCompileReason = `pre_action_plan_invalid:${parsed.reason}`;
      return false;
    }
    const profile = dependencies.getSelectedModel()?.semantic_axis_profile;
    if (
      !profile
      || parsed.value.model_id !== profile.model_id
      || parsed.value.profile_id !== profile.profile_id
      || parsed.value.profile_revision !== profile.revision
    ) {
      state.lastCompileReason = "pre_action_parameter_plan_profile_identity_mismatch";
      return false;
    }
    const previousRequestId = activePreActionRequests.get(turnId);
    if (previousRequestId === requestId) {
      return false;
    }
    const started = dependencies.startIdlePlan?.(
      parsed.value,
      requestId,
      "pre_action",
    ) ?? false;
    if (started) {
      if (previousRequestId) {
        dependencies.releaseIdlePlan?.(previousRequestId);
      }
      activePreActionRequests.set(turnId, requestId);
      while (activePreActionRequests.size > 256) {
        const oldestTurnId = activePreActionRequests.keys().next().value;
        if (typeof oldestTurnId !== "string") break;
        activePreActionRequests.delete(oldestTurnId);
      }
      console.info("[ModelEngine] pre-action candidate admitted to parameter mixer.", {
        turnId,
        requestId,
        durationMs: parsed.value.timing.duration_ms,
      });
    }
    return started;
  }

  function cancelPreAction(turnId: string | null = null, requestId?: string): void {
    if (turnId && requestId !== undefined) {
      blockPreActionRequest(turnId, requestId);
    } else {
      blockPreAction(turnId);
    }
    const requestIds = requestId !== undefined
      ? [requestId]
      : turnId
        ? [activePreActionRequests.get(turnId)].filter((value): value is string => Boolean(value))
        : [...activePreActionRequests.values()];
    for (const activeRequestId of requestIds) {
      dependencies.releaseIdlePlan?.(activeRequestId);
      for (const [activeTurnId, mappedRequestId] of activePreActionRequests) {
        if (mappedRequestId === activeRequestId) {
          activePreActionRequests.delete(activeTurnId);
        }
      }
    }
  }

  function handoffPreAction(turnId: string | null): void {
    const normalizedTurnId = normalizeTurnId(turnId);
    blockPreAction(normalizedTurnId);
    const requestId = normalizedTurnId
      ? activePreActionRequests.get(normalizedTurnId)
      : undefined;
    if (requestId && normalizedTurnId) {
      dependencies.releaseIdlePlan?.(requestId);
      activePreActionRequests.delete(normalizedTurnId);
    }
    console.info("[ModelEngine] pre-action candidate handed off to conversation.", {
      turnId: normalizedTurnId,
      releasedRequestId: requestId ?? null,
    });
  }

  function acceptInteractionMaterialAction(
    candidate: InteractionMaterialWork["candidate"],
    turnId: string,
    messageId: string,
  ): void {
    const scopeKey = buildInteractionMaterialScopeKey(turnId, messageId);
    if (retiredInteractionMaterialScopes.has(scopeKey)
      || interactionMaterialWorkByScope.has(scopeKey)
      || interactionMaterialWorkByScope.size >= MAX_PENDING_INTERACTION_MATERIALS
      || Date.now() >= candidate.expiresAt
      || !matchesSelectedProfile(candidate.parameterPlan)) return;
    const work = { turnId, messageId, candidate };
    interactionMaterialWorkByScope.set(scopeKey, work);
    if (activeInteractionMaterialSegment?.scopeKey === scopeKey) {
      startPreparedInteractionMaterial(scopeKey, work);
    }
  }

  function cancelMaterialRecipes(turnId?: string, reason = "interaction_material_turn_cancelled"): void {
    for (const [scopeKey, work] of interactionMaterialWorkByScope) {
      if (!turnId || work.turnId === turnId) {
        interactionMaterialWorkByScope.delete(scopeKey);
      }
    }
    const activePlan = activeInteractionMaterialPlan;
    if (activePlan && (!turnId || activePlan.turnId === turnId)) {
      releaseActiveInteractionMaterialPlan(reason);
    }
    if (!turnId || activeInteractionMaterialSegment?.turnId === turnId) {
      activeInteractionMaterialSegment = null;
    }
  }

  function cancelMaterialRecipeSegment(
    turnId: string | null,
    messageId: string,
    reason: string,
  ): void {
    const normalizedTurnId = normalizeTurnId(turnId);
    const normalizedMessageId = messageId.trim();
    if (!normalizedTurnId || !normalizedMessageId) {
      return;
    }
    const scopeKey = buildInteractionMaterialScopeKey(normalizedTurnId, normalizedMessageId);
    cancelInteractionMaterialScopeByKey(scopeKey, reason);
  }

  function handleInteractionMaterialSegmentStarted(
    turnId: string | null,
    messageId: string,
    playbackClockReader: MotionPlaybackClockReader | null,
  ): void {
    const normalizedTurnId = normalizeTurnId(turnId);
    const normalizedMessageId = messageId.trim();
    if (!normalizedTurnId || !normalizedMessageId) {
      releaseActiveInteractionMaterialPlan("material_segment_unscoped");
      activeInteractionMaterialSegment = null;
      return;
    }

    const scopeKey = buildInteractionMaterialScopeKey(
      normalizedTurnId,
      normalizedMessageId,
    );
    if (activeInteractionMaterialSegment?.scopeKey === scopeKey) {
      activeInteractionMaterialSegment.playbackClockReader = playbackClockReader;
      const currentWork = interactionMaterialWorkByScope.get(scopeKey);
      if (currentWork) {
        startPreparedInteractionMaterial(scopeKey, currentWork);
      }
      return;
    }

    if (activeInteractionMaterialSegment) {
      const previousScopeKey = activeInteractionMaterialSegment.scopeKey;
      retireInteractionMaterialScope(previousScopeKey);
      releaseActiveInteractionMaterialPlan("material_segment_handoff");
    }
    activeInteractionMaterialSegment = {
      scopeKey,
      turnId: normalizedTurnId,
      messageId: normalizedMessageId,
      playbackClockReader,
    };
    const work = interactionMaterialWorkByScope.get(scopeKey);
    if (work) {
      startPreparedInteractionMaterial(scopeKey, work);
    }
  }

  function handleInteractionMaterialSegmentTerminal(
    turnId: string | null,
    messageId: string,
    terminal: "completed" | "failed" | "interrupted",
    reason?: string,
  ): void {
    const normalizedTurnId = normalizeTurnId(turnId);
    const normalizedMessageId = messageId.trim();
    if (!normalizedTurnId || !normalizedMessageId) {
      return;
    }
    const scopeKey = buildInteractionMaterialScopeKey(
      normalizedTurnId,
      normalizedMessageId,
    );
    retireInteractionMaterialScope(scopeKey);
    if (activeInteractionMaterialSegment?.scopeKey === scopeKey) {
      activeInteractionMaterialSegment = null;
    }
    if (activeInteractionMaterialPlan?.scopeKey === scopeKey) {
      releaseActiveInteractionMaterialPlan(
        reason
          ? `material_segment_${terminal}:${reason}`
          : `material_segment_${terminal}`,
      );
    }
  }

  function startPreparedInteractionMaterial(scopeKey: string, work: InteractionMaterialWork): void {
    const segment = activeInteractionMaterialSegment;
    if (segment?.scopeKey !== scopeKey || interactionMaterialWorkByScope.get(scopeKey) !== work) return;
    retireInteractionMaterialScope(scopeKey);
    const { turnId, messageId, candidate } = work;
    const plan = candidate.parameterPlan;
    const lifecycle = {
      actionId: candidate.id,
      turnId,
      messageId,
      ...candidate.metadata,
      plan,
    };
    const reader = segment.playbackClockReader;
    const elapsedMs = reader?.getElapsedMs();
    if (!reader || elapsedMs == null || !Number.isFinite(elapsedMs)
      || elapsedMs >= plan.timing.duration_ms || Date.now() >= candidate.expiresAt
      || !matchesSelectedProfile(plan)) {
      reportInteractionMaterialLifecycle({
        ...lifecycle,
        phase: "failed",
        reason: "material_action_segment_window_unavailable",
      });
      return;
    }
    let registered = false;
    let pendingTerminal: IdleParameterPlanTerminalEvent | null = null;
    const finish = (event: IdleParameterPlanTerminalEvent): void => {
      if (activeInteractionMaterialPlan?.actionId === candidate.id) {
        activeInteractionMaterialPlan = null;
      }
      reportInteractionMaterialLifecycle({
        ...lifecycle,
        phase: event.status === "completed" ? "completed"
          : event.status === "stopped" ? "stopped" : "failed",
        reason: event.reason,
      });
    };
    const started = dependencies.startIdlePlan?.(
      plan, candidate.id, candidate.source,
      (event) => {
        if (registered) finish(event);
        else pendingTerminal = event;
      },
      reader,
    );
    if (!started) {
      reportInteractionMaterialLifecycle({ ...lifecycle, phase: "failed", reason: "material_action_not_admitted" });
      return;
    }
    activeInteractionMaterialPlan = { scopeKey, actionId: candidate.id, turnId };
    registered = true;
    reportInteractionMaterialLifecycle({ ...lifecycle, phase: "started" });
    if (pendingTerminal) finish(pendingTerminal);
  }

  function retireInteractionMaterialScope(scopeKey: string): void {
    interactionMaterialWorkByScope.delete(scopeKey);
    retiredInteractionMaterialScopes.add(scopeKey);
    if (retiredInteractionMaterialScopes.size > MAX_RETIRED_INTERACTION_MATERIALS) {
      const oldest = retiredInteractionMaterialScopes.values().next().value;
      if (oldest !== undefined) retiredInteractionMaterialScopes.delete(oldest);
    }
  }

  function releaseActiveInteractionMaterialPlan(reason: string): void {
    const activePlan = activeInteractionMaterialPlan;
    if (!activePlan) {
      return;
    }
    activeInteractionMaterialPlan = null;
    dependencies.releaseIdlePlan?.(activePlan.actionId, reason);
  }

  function cancelInteractionMaterialScopeByKey(scopeKey: string, reason: string): void {
    retireInteractionMaterialScope(scopeKey);
    if (activeInteractionMaterialPlan?.scopeKey === scopeKey) {
      releaseActiveInteractionMaterialPlan(reason);
    }
    if (activeInteractionMaterialSegment?.scopeKey === scopeKey) {
      activeInteractionMaterialSegment = null;
    }
  }

  function buildInteractionMaterialScopeKey(
    turnId: string,
    messageId: string,
  ): string {
    return `${turnId.length}:${turnId}:${messageId.length}:${messageId}`;
  }

  function reportInteractionMaterialLifecycle(
    event: InteractionMaterialLifecycleEvent,
  ): void {
    try {
      dependencies.onInteractionMaterialLifecycle?.(event);
    } catch (error) {
      console.warn("[ModelEngine] material action observer failed.", {
        actionId: event.actionId,
        phase: event.phase,
        error,
      });
    }
  }

  function blockPreAction(turnId: string | null): void {
    if (!turnId) return;
    preActionBlockedTurns.add(turnId);
    if (preActionBlockedTurns.size > 256) preActionBlockedTurns.delete(preActionBlockedTurns.values().next().value!);
  }

  function blockPreActionRequest(turnId: string, requestId: string): void {
    preActionBlockedRequests.add(buildPreActionRequestKey(turnId, requestId));
    if (preActionBlockedRequests.size > 256) {
      preActionBlockedRequests.delete(preActionBlockedRequests.values().next().value!);
    }
  }

  function buildPreActionRequestKey(turnId: string, requestId: string): string {
    return `${turnId.length}:${turnId}:${requestId.length}:${requestId}`;
  }

  function handlePlaybackTimelineStarted(
    playbackClock: MotionPlaybackClockContext,
  ): boolean {
    console.info("[ModelEngine] playback timeline start forwarded to motion runtime.", {
      turnId: playbackClock.turnId,
      messageId: playbackClock.messageId,
      timelineId: playbackClock.timelineId,
      source: playbackClock.source,
      phase: playbackClock.phase,
      currentTimeMs: playbackClock.currentTimeMs,
      durationMs: playbackClock.durationMs,
    });
    return runtimeScheduler.handlePlaybackTimelineStarted(playbackClock);
  }

  function preparePlaybackTimeline(
    playbackClock: MotionPlaybackClockContext,
  ): MotionTimelinePreparationResult {
    const audioDurationMs = typeof playbackClock.durationMs === "number"
      && Number.isFinite(playbackClock.durationMs)
      && playbackClock.durationMs > 0
      ? playbackClock.durationMs
      : null;
    if (
      playbackClock.source !== "audio_pending"
      && playbackClock.source !== "audio"
      || playbackClock.phase === "terminal"
      || audioDurationMs === null
    ) {
      return {
        status: "failed",
        reason: "motion_preparation_requires_active_audio_duration",
      };
    }

    if (playbackClock.source === "audio" && playbackClock.currentTimeMs >= audioDurationMs) {
      return { status: "not_applicable", reason: "audio_window_ended_before_motion_preparation" };
    }

    const normalizedMessageId = playbackClock.messageId.trim();
    if (!normalizedMessageId) {
      return {
        status: "failed",
        reason: "motion_preparation_message_id_missing",
      };
    }
    const preparation = runtimeScheduler.getPendingPayloadForTimeline(playbackClock);
    if (!preparation) {
      return {
        status: "not_applicable",
        reason: "adapter_motion_plan_not_available",
      };
    }
    const motionPayload = preparation.payload;
    if (
      motionPayload.kind === "parameter_plan"
      || (motionPayload.kind === "semantic_intent"
        && Boolean(motionPayload.intent.motion_resource_id))
    ) {
      return { status: "prepared", source: "queued_motion" };
    }
    return {
      status: "failed",
      source: "queued_motion",
      reason: "adapter_parameter_plan_required",
    };
  }

  function startCompiledPreviewPlan(
    plan: MotionPlanPayload,
    requestId: string,
  ): boolean {
    const normalizedRequestId = requestId.trim();
    if (!normalizedRequestId) {
      state.lastCompileReason = "manual_preview_request_id_missing";
      return false;
    }
    if (activePlaybackRun?.origin === "conversation") {
      state.lastCompileReason = "manual_preview_rejected_conversation_motion_active";
      pushHistory("error", "动作预览被拒绝：当前会话动作仍在播放。");
      return false;
    }

    const selectedModel = dependencies.getSelectedModel();
    if (!selectedModel) {
      state.lastCompileReason = "missing_selected_model";
      return false;
    }
    let notifiedStarted = false;
    const notifyStarted = (runId: string, startedPlan: MotionPlanPayload): void => {
      const normalizedRunId = runId.trim();
      if (!normalizedRunId) {
        return;
      }
      notifiedStarted = true;
      motionStartDependencies.onPlanStarted({
        model: selectedModel,
        messageId: normalizedRequestId,
        turnId: null,
        playbackTurnId: null,
        playbackOrigin: "manual_preview",
        startReason: "compiled_semantic_motion_preview",
        queuedDelayMs: 0,
        payloadKind: "parameter_plan",
        executionKind: "parameter_plan",
        diagnostics: null,
        plan: startedPlan,
        playerMessage: dependencies.getPlayerMessage?.() || "动作预览播放中。",
        runId: normalizedRunId,
      });
    };
    const startResult = dependencies.playPlan(plan, selectedModel, {
      requiresPlaybackClock: false,
      onStarted: (startedPlan, runId) => notifyStarted(runId, startedPlan),
    });
    if (startResult.status === "rejected") {
      state.lastCompileReason = startResult.reason.trim()
        || "compiled_semantic_motion_preview_start_failed";
      setState("failed", state.lastCompileReason, null);
      return false;
    }
    if (!notifiedStarted) {
      state.lastCompileReason = "motion_player_started_without_run_id";
      setState("failed", state.lastCompileReason, null);
      return false;
    }
    setState("playing", "动作预览播放中。", null);
    return true;
  }

  function previewMotionIntent(payload: NormalizedMotionPayload, requestId: string): boolean {
    if (activePlaybackRun?.origin === "conversation" || state.pendingCount > 0) {
      state.lastCompileReason = "manual_preview_rejected_conversation_motion_active";
      return false;
    }
    if (!payload.intent.motion_resource_id) {
      state.lastCompileReason = "motion_preview_requires_adapter_compiled_plan";
      return false;
    }
    const idle = payload.intent.mode === "idle";
    return startNormalizedMotionPayload(payload, {
      turnId: null, messageId: requestId, playbackTurnId: null, playbackOrigin: "manual_preview",
      assistantText: "", speechCues: [], startReason: idle ? "idle_motion" : "manual_preview",
      motionSource: idle ? "local" : null, queuedDelayMs: 0,
      playbackClock: null, playbackClockReader: null,
    }, motionStartDependencies, runtimeStateController);
  }

  function cancelManualPreview(): void {
    if (activePlaybackRun?.origin === "manual_preview") {
      stopActivePlayback("conversation_started", "已结束动作预览。");
    }
  }

  function previewRecordedParameterPlan(
    plan: MotionPlanPayload,
    semanticMotion: CompiledSemanticMotion | null,
    requestId: string,
  ): boolean {
    const selectedModel = dependencies.getSelectedModel();
    if (!selectedModel) {
      state.lastCompileReason = "missing_selected_model";
      return false;
    }
    const parsed = parseSemanticParameterPlan(plan);
    if (!parsed.ok) {
      state.lastCompileReason = `manual_preview_recorded_plan_invalid:${parsed.reason}`;
      state.lastCompileDiagnostics = semanticMotion?.diagnostics ?? null;
      return false;
    }
    const profile = selectedModel.semantic_axis_profile;
    if (
      !profile
      || parsed.value.model_id !== profile.model_id
      || parsed.value.profile_id !== profile.profile_id
      || parsed.value.profile_revision !== profile.revision
    ) {
      state.lastCompileReason = "manual_preview_recorded_plan_profile_mismatch";
      state.lastCompileDiagnostics = semanticMotion?.diagnostics ?? null;
      return false;
    }
    state.lastCompileReason = "";
    state.lastCompileDiagnostics = semanticMotion?.diagnostics ?? null;
    return startCompiledPreviewPlan(parsed.value, requestId);
  }

  function startThinkingSway(turnId: string): boolean {
    const normalizedTurnId = normalizeTurnId(turnId);
    if (!normalizedTurnId) {
      return false;
    }
    if (normalizedTurnId === lastThinkingTurnId) return thinkingSwayTurnId === normalizedTurnId;
    releaseThinkingSway();
    lastThinkingTurnId = normalizedTurnId;
    if (activePlaybackRun?.origin === "pre_action" || activePlaybackRun?.turnId === normalizedTurnId) return false;
    const selectedModel = dependencies.getSelectedModel();
    if (!selectedModel) {
      return false;
    }
    const input = buildThinkingSwayInput(selectedModel);
    if (!input) {
      console.warn("[InteractionSway] no usable lateral semantic axis.", { turnId: normalizedTurnId });
      return false;
    }
    const started = dependencies.startInteractionSway(input);
    if (started) {
      thinkingSwayTurnId = normalizedTurnId;
    }
    console.info("[InteractionSway] thinking sway requested.", {
      turnId: normalizedTurnId,
      axisId: input.axisId,
      bindingCount: input.bindings.length,
      started,
    });
    return started;
  }

  function releaseThinkingSway(turnId: string | null = null): void {
    const normalizedTurnId = normalizeTurnId(turnId);
    if (!thinkingSwayTurnId || (normalizedTurnId && thinkingSwayTurnId !== normalizedTurnId)) {
      return;
    }
    dependencies.stopInteractionSway();
    thinkingSwayTurnId = null;
  }

  function handlePlaybackTerminal(
    event: ModelEnginePlaybackTerminalEvent,
  ): ModelEngineActivePlaybackRun | null {
    if (activePlaybackPlanRunId === event.runId) {
      activePlaybackPlan = null;
      activePlaybackPlanRunId = null;
    }
    const completedRun = activePlaybackRun?.runId === event.runId
      ? activePlaybackRun
      : null;
    if (!completedRun) {
      return null;
    }
    if (activePlaybackRun?.runId === event.runId) {
      activePlaybackRun = null;
    }
    if (event.status === "failed" || event.status === "rejected") {
      setState(
        "failed",
        event.reason || "动作执行失败。",
        state.lastCompileDiagnostics,
      );
    } else {
      setState(
        "idle",
        event.reason ? `动作已停止（${event.reason}）。` : "动作执行完成。",
        null,
      );
    }
    return completedRun;
  }

  function stopActivePlayback(reason: string, idleMessage: string): void {
    let stopFailed = false;
    let stopError: unknown = null;
    try {
      dependencies.stopPlan(reason);
    } catch (error) {
      stopFailed = true;
      stopError = error;
      console.error("[ModelEngine] active playback stop failed.", { reason, error });
    } finally {
      activePlaybackRun = null;
      activePlaybackPlan = null;
      activePlaybackPlanRunId = null;
      state.lastCompileReason = "";
      if (stopFailed) {
        setState("failed", `动作引擎停止失败（${reason}）。`, null);
      } else {
        setState("idle", idleMessage, null);
      }
    }
    if (stopFailed) {
      throw stopError;
    }
  }

  function stop(reason = "stopped"): void {
    cancelMaterialRecipes(undefined, `model_engine_stopped:${reason}`);
    releaseIdleMotion();
    activePreActionRequests.clear();
    runtimeScheduler.clearAllPendingPayloads();
    releaseThinkingSway();
    lastThinkingTurnId = null;
    stopActivePlayback(
      reason,
      reason === "stopped"
        ? "动作引擎已停止。"
        : `动作引擎已停止（${reason}）。`,
    );
  }

  function interruptPlaybackSegment(
    turnId: string | null,
    messageId: string,
    reason: string,
  ): void {
    cancelMaterialRecipeSegment(turnId, messageId, reason);
    runtimeScheduler.cancelPendingPayloadForSegment(turnId, messageId);
    const normalizedTurnId = normalizeTurnId(turnId);
    const normalizedMessageId = messageId.trim();
    const activeRunMatches = activePlaybackRun?.turnId === normalizedTurnId
      && activePlaybackRun.messageId === normalizedMessageId;
    if (!activeRunMatches) {
      return;
    }
    stopActivePlayback(reason, `动作引擎已停止（${reason}）。`);
  }

  function handoffPlaybackSegment(turnId: string | null, messageId: string): boolean {
    runtimeScheduler.cancelPendingPayloadForSegment(turnId, messageId);
    if (activePlaybackRun?.turnId !== normalizeTurnId(turnId)
      || activePlaybackRun.messageId !== messageId.trim()) return false;
    // Keep the run, plan and response state alive until it drains or a new plan
    // inherits its parameter offsets and velocity through the existing mixer.
    return dependencies.releasePlan();
  }

  return {
    state: readonly(state),
    ingestOutputSegmentMotion,
    startIdleMotion,
    releaseIdleMotion,
    startPreAction,
    cancelPreAction,
    handoffPreAction,
    acceptInteractionMaterialAction,
    cancelMaterialRecipes,
    handleInteractionMaterialSegmentStarted,
    handleInteractionMaterialSegmentTerminal,
    preparePlaybackTimeline,
    handlePlaybackTimelineStarted,
    previewRecordedParameterPlan,
    previewMotionIntent,
    cancelManualPreview,
    startThinkingSway,
    releaseThinkingSway,
    handlePlaybackTerminal,
    interruptPlaybackSegment,
    handoffPlaybackSegment,
    stop,
  };
}
