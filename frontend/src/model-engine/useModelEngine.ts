import { reactive, readonly } from "vue";
import {
  createMotionRuntimeScheduler,
  type StartPayloadContext,
} from "./runtime/motionRuntimeScheduler.js";
import {
  buildSpeechOnlyMotionRequest,
  type SpeechOnlyMotionRequest,
} from "./runtime/speechOnlyMotion.js";
import type {
  InboundPayloadContext,
  MotionPlaybackClockReader,
} from "./contracts.js";
import type { NormalizedMotionPayload } from "../types/motion.js";
import type {
  ModelSummary,
  MotionPlanPayload,
  OutputSegmentSpeechCue,
} from "../types/protocol.js";
import type { IdleParameterPlanTerminalEvent } from "../types/direct-parameter-plan.js";
import type { IdleParameterPlanTerminalCallback } from "../types/live2d-runtime.d.ts";
import type {
  CompileDiagnostics,
  CompiledSemanticMotion,
} from "../types/compiledSemanticMotion.js";
import { compileModelParameterPlan } from "./compiler/compileModelParameterPlan.js";
import { compileParameterMotionIntent } from "./compiler/compileParameterMotionIntent.js";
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
  prepareSemanticMotionPayload,
  prepareSpeechOnlyMotionRequest,
  startNormalizedMotionPayload,
  startSpeechOnlyMotionRequest,
  type PreparedSemanticMotionPayload,
} from "./runtime/motionStart.js";
import { buildThinkingSwayInput } from "./runtime/interactionSway.js";
import {
  prepareMaterialMotionAction,
} from "./composer/materialMotionAction.js";
import type {
  MaterialCompositionRecipeId,
} from "./composer/materialMotionComposer.js";
import {
  createContinuityEnvelope,
  mergeContinuityHandoff,
  type ContinuityEnvelope,
} from "./compiler/performanceGovernor.js";
import { MAX_IDLE_MOTION_STEPS } from "./constants.js";

function buildSpeechCueKey(cues: readonly OutputSegmentSpeechCue[]): string {
  return cues
    .map((cue) => `${cue.kind}:${cue.phrase_index}:${cue.position}`)
    .join("|");
}

const MAX_PREPARED_SEMANTIC_MOTIONS = 64;
const PREPARED_SEMANTIC_MOTION_TTL_MS = 30_000;
const MAX_PENDING_INTERACTION_MATERIALS = 256;
const MAX_STARTED_INTERACTION_MATERIALS = 512;

export interface IdleMotionStartResult {
  durationMs: number;
}

type PreparedMaterialMotionAction = Awaited<
  ReturnType<typeof prepareMaterialMotionAction>
>;
type ReadyMaterialMotionAction = Extract<
  PreparedMaterialMotionAction,
  { ok: true }
>;

interface InteractionMaterialWork {
  turnId: string;
  messageId: string;
  recipeId: MaterialCompositionRecipeId;
  actionId: string;
  modelIdentity: string;
  prepared: ReadyMaterialMotionAction | null;
}

interface ActiveInteractionMaterialPlan {
  scopeKey: string;
  actionId: string;
  turnId: string;
  messageId: string;
  recipeId: MaterialCompositionRecipeId;
  prepared: ReadyMaterialMotionAction;
}

interface ActiveInteractionMaterialSegment {
  scopeKey: string;
  turnId: string;
  messageId: string;
  playbackClockReader: MotionPlaybackClockReader | null;
}

interface PreparedSemanticMotionEntry {
  payload: NormalizedMotionPayload | null;
  durationMs: number;
  originMs: number;
  assistantText: string;
  speechCueKey: string;
  prepared: PreparedSemanticMotionPayload;
  expiresAtMs: number;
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
  let continuityEnvelope: ContinuityEnvelope | null = null;
  let thinkingSwayTurnId: string | null = null;
  let lastThinkingTurnId: string | null = null;
  const preparedSemanticMotions = new Map<string, PreparedSemanticMotionEntry>();
  const preparedMotionExpiryTimers = new Map<string, ReturnType<typeof setTimeout>>();
  const interactionMaterialWorkByScope = new Map<string, InteractionMaterialWork>();
  const startedInteractionMaterialScopes = new Set<string>();
  let activeInteractionMaterialPlan: ActiveInteractionMaterialPlan | null = null;
  let activeInteractionMaterialSegment: ActiveInteractionMaterialSegment | null = null;

  function buildSegmentKey(turnId: string | null, messageId: string): string {
    const normalizedTurnId = normalizeTurnId(turnId);
    const normalizedMessageId = messageId.trim();
    if (!normalizedTurnId || !normalizedMessageId) {
      throw new Error("Prepared motion requires turnId and messageId.");
    }
    return `${normalizedTurnId.length}:${normalizedTurnId}:${normalizedMessageId}`;
  }

  function discardPreparedSemanticMotion(key: string): void {
    const expiryTimer = preparedMotionExpiryTimers.get(key);
    if (expiryTimer !== undefined) {
      clearTimeout(expiryTimer);
      preparedMotionExpiryTimers.delete(key);
    }
    preparedSemanticMotions.delete(key);
  }

  function prunePreparedSemanticMotions(): void {
    const now = performance.now();
    for (const [key, entry] of preparedSemanticMotions) {
      if (entry.expiresAtMs <= now) {
        discardPreparedSemanticMotion(key);
      }
    }
  }

  function schedulePreparedSemanticMotionExpiry(
    key: string,
    entry: PreparedSemanticMotionEntry,
  ): void {
    const previousTimer = preparedMotionExpiryTimers.get(key);
    if (previousTimer !== undefined) {
      clearTimeout(previousTimer);
    }
    const delayMs = Math.max(
      0,
      Math.ceil(entry.expiresAtMs - performance.now()),
    );
    const expiryTimer = setTimeout(() => {
      if (preparedMotionExpiryTimers.get(key) !== expiryTimer) {
        return;
      }
      preparedMotionExpiryTimers.delete(key);
      const current = preparedSemanticMotions.get(key);
      if (current !== entry) {
        return;
      }
      if (performance.now() < entry.expiresAtMs) {
        schedulePreparedSemanticMotionExpiry(key, entry);
        return;
      }
      preparedSemanticMotions.delete(key);
      console.debug("[ModelEngine] prepared motion cache entry expired.", { key });
    }, delayMs);
    preparedMotionExpiryTimers.set(key, expiryTimer);
  }

  function getPreparedSemanticMotion(key: string): PreparedSemanticMotionEntry | undefined {
    const entry = preparedSemanticMotions.get(key);
    if (!entry) {
      return undefined;
    }
    if (entry.expiresAtMs <= performance.now()) {
      discardPreparedSemanticMotion(key);
      return undefined;
    }
    return entry;
  }

  function rememberPreparedSemanticMotion(
    key: string,
    entry: Omit<PreparedSemanticMotionEntry, "expiresAtMs">,
  ): void {
    discardPreparedSemanticMotion(key);
    prunePreparedSemanticMotions();
    while (preparedSemanticMotions.size >= MAX_PREPARED_SEMANTIC_MOTIONS) {
      const oldestKey = preparedSemanticMotions.keys().next().value;
      if (typeof oldestKey !== "string") {
        break;
      }
      discardPreparedSemanticMotion(oldestKey);
      console.debug("[ModelEngine] prepared motion cache entry evicted.", {
        key: oldestKey,
        capacity: MAX_PREPARED_SEMANTIC_MOTIONS,
      });
    }
    const preparedEntry: PreparedSemanticMotionEntry = {
      ...entry,
      expiresAtMs: performance.now() + PREPARED_SEMANTIC_MOTION_TTL_MS,
    };
    preparedSemanticMotions.set(key, preparedEntry);
    schedulePreparedSemanticMotionExpiry(key, preparedEntry);
  }

  function clearPreparedSemanticMotions(): void {
    for (const key of preparedSemanticMotions.keys()) {
      discardPreparedSemanticMotion(key);
    }
    preparedMotionExpiryTimers.clear();
  }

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

  function rejectDeferredMotionWindow(): false {
    const reason = "late_motion_audio_window_unavailable";
    state.lastCompileReason = reason;
    setState("failed", `动作启动失败：${reason}`, null);
    pushHistory("error", `动作启动失败：${reason}`);
    return false;
  }

  function withPlaybackClockOrigin(context: StartPayloadContext, originMs: number): StartPayloadContext {
    const clock = context.playbackClock;
    const reader = context.playbackClockReader;
    return {
      ...context,
      playbackClock: clock ? {
        ...clock,
        currentTimeMs: Math.max(0, clock.currentTimeMs - originMs),
        durationMs: clock.durationMs === null ? null : Math.max(0, clock.durationMs - originMs),
      } : null,
      playbackClockReader: reader ? {
        getElapsedMs() {
          const elapsedMs = reader.getElapsedMs();
          return elapsedMs !== null && Number.isFinite(elapsedMs)
            ? Math.max(0, elapsedMs - originMs)
            : null;
        },
      } : null,
    };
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
    getContinuityEnvelope: () => continuityEnvelope,
    onPlanStarted: (event) => {
      // A resource may take the foreground while a parameter plan is still
      // fading. Retain that plan for the next parameter handoff until its own
      // terminal arrives; the foreground run alone cannot identify its owner.
      if (event.executionKind === "parameter_plan") {
        activePlaybackPlan = event.plan;
        activePlaybackPlanRunId = event.runId;
      }
      continuityEnvelope = event.executionKind === "parameter_plan"
        ? createContinuityEnvelope({
            runId: event.runId,
            origin: event.playbackOrigin,
            turnId: normalizeTurnId(event.turnId),
            messageId: event.messageId,
            semanticMotion: event.semanticMotion,
            plan: event.plan,
          })
        : null;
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
    onStartPayload: (payload: NormalizedMotionPayload, context: StartPayloadContext) => {
      console.info("[ModelEngine] scheduler requested motion start.", {
        kind: payload.kind,
        turnId: context.turnId,
        messageId: context.messageId,
        startReason: context.startReason,
        queuedDelayMs: context.queuedDelayMs,
        lateByMs: context.lateByMs ?? null,
        timeline: context.playbackClock,
      });
      const key = buildSegmentKey(context.turnId, context.messageId);
      const cached = getPreparedSemanticMotion(key);
      let prepared = payload.kind === "semantic_intent"
        && cached?.payload === payload
        && cached.assistantText === context.assistantText
        && cached.speechCueKey === buildSpeechCueKey(context.speechCues)
        ? cached.prepared
        : null;
      discardPreparedSemanticMotion(key);
      let startContext = prepared && cached
        ? withPlaybackClockOrigin(context, cached.originMs)
        : context;
      if (!prepared && context.playbackClock?.source === "audio") {
        const clock = context.playbackClock;
        const reader = context.playbackClockReader;
        const originMs = reader?.getElapsedMs();
        if (
          (clock.phase !== "playing" && clock.phase !== "paused")
          || !reader
          || originMs === null || originMs === undefined
          || !Number.isFinite(originMs) || originMs < 0
          || (clock.durationMs !== null
            && (!Number.isFinite(clock.durationMs) || clock.durationMs <= originMs))
        ) {
          return rejectDeferredMotionWindow();
        }
        // A deferred payload missed duration-ready preparation. Prepare it now,
        // with both the plan and its clock measured from this same audio sample.
        // Keep the original reader so pauses, cancellation and drain still belong
        // to the existing segment; do not create a second playback clock.
        startContext = withPlaybackClockOrigin(context, originMs);
        console.info("[ModelEngine] preparing deferred motion on active audio.", {
          turnId: context.turnId,
          messageId: context.messageId,
          audioOriginMs: originMs,
          remainingAudioMs: startContext.playbackClock?.durationMs,
        });
        prepared = prepareSemanticMotionPayload(
          payload,
          startContext,
          motionStartDependencies,
          runtimeStateController,
        );
        if (!prepared) return false;
        // The device clock advances even while synchronous compilation blocks
        // the renderer. Do not start a now-expired plan or a retired timeline.
        const preparedAtMs = reader.getElapsedMs();
        if (
          preparedAtMs === null || !Number.isFinite(preparedAtMs)
          || (clock.durationMs !== null && preparedAtMs >= clock.durationMs)
        ) {
          return rejectDeferredMotionWindow();
        }
      }
      return startNormalizedMotionPayload(
        payload,
        startContext,
        motionStartDependencies,
        runtimeStateController,
        prepared,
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

  function ingestNormalizedPayload(
    payload: NormalizedMotionPayload,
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
    payload: NormalizedMotionPayload,
    expiresAt: number,
    options: {
      motionSource?: string | null;
      actionId?: string | null;
      actionSource?: string | null;
      parameterPlan?: MotionPlanPayload;
      onTerminal?: IdleParameterPlanTerminalCallback;
    } = {},
  ): IdleMotionStartResult | null {
    if (activePlaybackRun || thinkingSwayTurnId || state.pendingCount > 0
      || Date.now() >= expiresAt || payload.kind !== "semantic_intent") return null;
    if (!payload.intent.motion_steps
      || payload.intent.motion_steps.length < 1
      || payload.intent.motion_steps.length > MAX_IDLE_MOTION_STEPS
      || payload.intent.motion_resource_id
      || payload.intent.expression_resource_id) return null;
    const model = dependencies.getSelectedModel();
    if (!model) return null;
    const actionId = options.actionId?.trim()
      || `ambient:${Date.now()}:${Math.random().toString(36).slice(2)}`;
    if (options.parameterPlan) {
      const parsed = parseSemanticParameterPlan(options.parameterPlan);
      const profile = model.semantic_axis_profile;
      if (
        !parsed.ok
        || !profile
        || parsed.value.mode !== "idle"
        || parsed.value.model_id !== profile.model_id
        || parsed.value.profile_id !== profile.profile_id
        || parsed.value.profile_revision !== profile.revision
        || Date.now() >= expiresAt
      ) {
        return null;
      }
      if (!dependencies.startIdlePlan?.(
        parsed.value,
        actionId,
        options.actionSource ?? undefined,
        options.onTerminal,
      )) {
        return null;
      }
      return { durationMs: parsed.value.timing.duration_ms };
    }
    const result = compileParameterMotionIntent(payload.intent, {
      model, source: "idle_motion",
      motionSource: options.motionSource ?? "neurobrain_passive_stream",
      speechActive: false,
      settings: dependencies.getSettings(),
      samplingIdentity: {
        turnId: "ambient",
        messageId: actionId,
      },
    });
    if (!result.ok || !result.plan || Date.now() >= expiresAt) return null;
    // Idle playback owns no Turn, public engine state, history or timeline.
    if (!dependencies.startIdlePlan?.(
      result.plan,
      actionId,
      options.actionSource ?? undefined,
      options.onTerminal,
    )) {
      return null;
    }
    return { durationMs: result.plan.timing.duration_ms };
  }

  function releaseIdleMotion(actionId?: string, reason?: string): void {
    dependencies.releaseIdlePlan?.(actionId, reason);
  }

  function startPreAction(
    payload: NormalizedMotionPayload,
    turnId: string,
    requestId: string,
  ): boolean {
    if (
      preActionBlockedTurns.has(turnId)
      || preActionBlockedRequests.has(buildPreActionRequestKey(turnId, requestId))
      || activePlaybackRun?.origin === "manual_preview"
      || payload.kind !== "semantic_intent"
    ) return false;

    const prepared = prepareSemanticMotionPayload(payload, {
      turnId, messageId: requestId, playbackTurnId: null, playbackOrigin: "pre_action",
      assistantText: "", speechCues: [], startReason: "input_pre_action", queuedDelayMs: 0,
      playbackClock: null, playbackClockReader: null,
    }, motionStartDependencies, runtimeStateController);
    if (!prepared || prepared.kind !== "parameter_plan") {
      return false;
    }
    const previousRequestId = activePreActionRequests.get(turnId);
    if (previousRequestId === requestId) {
      return false;
    }
    const started = dependencies.startIdlePlan?.(
      prepared.plan,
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
        durationMs: prepared.plan.timing.duration_ms,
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

  function acceptMaterialRecipe(
    recipeId: MaterialCompositionRecipeId,
    turnId: string,
    messageId: string,
  ): void {
    prepareInteractionMaterialRecipe({
      recipeId,
      turnId,
      messageId,
    });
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
    if (
      !interactionMaterialWorkByScope.has(scopeKey)
      && activeInteractionMaterialPlan?.scopeKey !== scopeKey
      && activeInteractionMaterialSegment?.scopeKey !== scopeKey
    ) {
      return;
    }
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
      interactionMaterialWorkByScope.delete(previousScopeKey);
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
    interactionMaterialWorkByScope.delete(scopeKey);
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

  function prepareInteractionMaterialRecipe(options: {
    recipeId: MaterialCompositionRecipeId;
    turnId: string;
    messageId: string;
  }): void {
    const normalizedTurnId = normalizeTurnId(options.turnId);
    const normalizedMessageId = options.messageId.trim();
    if (!normalizedTurnId || !normalizedMessageId) {
      return;
    }

    const scopeKey = buildInteractionMaterialScopeKey(
      normalizedTurnId,
      normalizedMessageId,
    );
    if (
      interactionMaterialWorkByScope.has(scopeKey)
      || activeInteractionMaterialPlan?.scopeKey === scopeKey
      || startedInteractionMaterialScopes.has(scopeKey)
    ) {
      return;
    }
    if (interactionMaterialWorkByScope.size >= MAX_PENDING_INTERACTION_MATERIALS) {
      console.warn("[ModelEngine] interaction material queue is full.", {
        turnId: normalizedTurnId,
        messageId: normalizedMessageId,
      });
      return;
    }
    const model = dependencies.getSelectedModel();
    const profile = model?.semantic_axis_profile;
    const actionId = buildInteractionMaterialActionId(
      normalizedTurnId,
      normalizedMessageId,
    );
    if (!model || !profile) {
      interactionMaterialWorkByScope.delete(scopeKey);
      reportInteractionMaterialLifecycle({
        phase: "failed",
        actionId,
        turnId: normalizedTurnId,
        messageId: normalizedMessageId,
        recipeId: options.recipeId,
        reason: "material_recipe_model_or_profile_unavailable",
      });
      return;
    }
    const modelIdentity = getInteractionMaterialModelIdentity(model);
    const work: InteractionMaterialWork = {
      turnId: normalizedTurnId,
      messageId: normalizedMessageId,
      recipeId: options.recipeId,
      actionId,
      modelIdentity,
      prepared: null,
    };
    interactionMaterialWorkByScope.set(scopeKey, work);
    const allowedAxisIds = profile.axes
      .filter((axis) =>
        (axis.control_role === "primary" || axis.control_role === "hint")
        && axis.parameter_bindings.length > 0)
      .map((axis) => axis.id);

    void prepareMaterialMotionAction({
      model,
      recipeId: options.recipeId,
      seed: `interaction-material:${model.name}:${normalizedTurnId}:${normalizedMessageId}`,
      allowedAxisIds,
      settings: dependencies.getSettings(),
      actionId,
      pacing: "interaction",
    }).then((result) => {
      if (interactionMaterialWorkByScope.get(scopeKey) !== work) {
        return;
      }
      if (getInteractionMaterialModelIdentity(dependencies.getSelectedModel()) !== modelIdentity) {
        interactionMaterialWorkByScope.delete(scopeKey);
        reportInteractionMaterialLifecycle({
          phase: "failed",
          actionId,
          turnId: normalizedTurnId,
          messageId: normalizedMessageId,
          recipeId: options.recipeId,
          reason: "material_recipe_model_changed_during_preparation",
        });
        return;
      }
      if (!result.ok) {
        interactionMaterialWorkByScope.delete(scopeKey);
        console.debug("[ModelEngine] interaction material recipe unavailable.", {
          recipeId: options.recipeId,
          turnId: normalizedTurnId,
          messageId: normalizedMessageId,
          reason: result.reason,
        });
        reportInteractionMaterialLifecycle({
          phase: "failed",
          actionId,
          turnId: normalizedTurnId,
          messageId: normalizedMessageId,
          recipeId: options.recipeId,
          reason: result.reason,
        });
        return;
      }
      work.prepared = result;
      const activeSegment = activeInteractionMaterialSegment;
      if (activeSegment?.scopeKey === scopeKey) {
        startPreparedInteractionMaterial(scopeKey, work);
      }
    }).catch((error: unknown) => {
      if (interactionMaterialWorkByScope.get(scopeKey) === work) {
        interactionMaterialWorkByScope.delete(scopeKey);
        reportInteractionMaterialLifecycle({
          phase: "failed",
          actionId,
          turnId: normalizedTurnId,
          messageId: normalizedMessageId,
          recipeId: options.recipeId,
          reason: error instanceof Error ? error.message : String(error),
        });
      }
      console.warn("[ModelEngine] interaction material recipe preparation failed.", {
        recipeId: options.recipeId,
        turnId: normalizedTurnId,
        messageId: normalizedMessageId,
        error,
      });
    });
  }

  function startPreparedInteractionMaterial(
    scopeKey: string,
    work: InteractionMaterialWork,
  ): void {
    if (
      interactionMaterialWorkByScope.get(scopeKey) !== work
      || activeInteractionMaterialSegment?.scopeKey !== scopeKey
      || !work.prepared
    ) {
      return;
    }
    const activeSegment = activeInteractionMaterialSegment;
    if (!activeSegment) {
      return;
    }
    const playbackClockReader = activeSegment.playbackClockReader;
    const elapsedMs = playbackClockReader?.getElapsedMs();
    if (
      typeof elapsedMs === "number"
      && Number.isFinite(elapsedMs)
      && elapsedMs >= work.prepared.parameterPlan.timing.duration_ms
    ) {
      interactionMaterialWorkByScope.delete(scopeKey);
      reportInteractionMaterialLifecycle({
        phase: "failed",
        actionId: work.actionId,
        turnId: work.turnId,
        messageId: work.messageId,
        recipeId: work.recipeId,
        reason: "material_recipe_preparation_missed_segment_window",
        fragmentIds: work.prepared.fragmentIds,
        atomIds: work.prepared.atomIds,
        intent: work.prepared.intent,
        plan: work.prepared.parameterPlan,
      });
      return;
    }

    startedInteractionMaterialScopes.delete(scopeKey);
    startedInteractionMaterialScopes.add(scopeKey);
    while (startedInteractionMaterialScopes.size > MAX_STARTED_INTERACTION_MATERIALS) {
      const oldestScopeKey = startedInteractionMaterialScopes.values().next().value;
      if (typeof oldestScopeKey !== "string") {
        break;
      }
      startedInteractionMaterialScopes.delete(oldestScopeKey);
    }
    interactionMaterialWorkByScope.delete(scopeKey);
    const activePlan: ActiveInteractionMaterialPlan = {
      scopeKey,
      actionId: work.actionId,
      turnId: work.turnId,
      messageId: work.messageId,
      recipeId: work.recipeId,
      prepared: work.prepared,
    };
    let registered = false;
    let pendingTerminal: IdleParameterPlanTerminalEvent | null = null;
    const finish = (event: IdleParameterPlanTerminalEvent): void => {
      if (activeInteractionMaterialPlan?.actionId === event.actionId) {
        activeInteractionMaterialPlan = null;
      }
      const phase = event.status === "completed"
        ? "completed"
        : event.status === "stopped"
          ? "stopped"
          : "failed";
      reportInteractionMaterialLifecycle({
        phase,
        actionId: activePlan.actionId,
        turnId: activePlan.turnId,
        messageId: activePlan.messageId,
        recipeId: activePlan.recipeId,
        ...(event.reason ? { reason: event.reason } : {}),
        fragmentIds: activePlan.prepared.fragmentIds,
        atomIds: activePlan.prepared.atomIds,
        intent: activePlan.prepared.intent,
        plan: activePlan.prepared.parameterPlan,
      });
    };
    const started = dependencies.startIdlePlan?.(
      work.prepared.parameterPlan,
      work.actionId,
      "material_composition",
      (event) => {
        if (!registered) {
          pendingTerminal = event;
          return;
        }
        finish(event);
      },
      playbackClockReader ?? undefined,
    ) ?? false;
    if (!started) {
      reportInteractionMaterialLifecycle({
        phase: "failed",
        actionId: work.actionId,
        turnId: work.turnId,
        messageId: work.messageId,
        recipeId: work.recipeId,
        reason: "material_recipe_not_admitted",
        fragmentIds: work.prepared.fragmentIds,
        atomIds: work.prepared.atomIds,
        intent: work.prepared.intent,
        plan: work.prepared.parameterPlan,
      });
      return;
    }
    activeInteractionMaterialPlan = activePlan;
    registered = true;
    console.info("[ModelEngine] interaction material recipe admitted to parameter mixer.", {
      recipeId: work.recipeId,
      turnId: work.turnId,
      messageId: work.messageId,
      fragmentIds: work.prepared.fragmentIds,
      atomIds: work.prepared.atomIds,
      elapsedMs: elapsedMs ?? 0,
    });
    reportInteractionMaterialLifecycle({
      phase: "started",
      actionId: work.actionId,
      turnId: work.turnId,
      messageId: work.messageId,
      recipeId: work.recipeId,
      fragmentIds: work.prepared.fragmentIds,
      atomIds: work.prepared.atomIds,
      intent: work.prepared.intent,
      plan: work.prepared.parameterPlan,
    });
    if (pendingTerminal) {
      finish(pendingTerminal);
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
    interactionMaterialWorkByScope.delete(scopeKey);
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

  function buildInteractionMaterialActionId(
    turnId: string,
    messageId: string,
  ): string {
    return `material:conversation:${buildInteractionMaterialScopeKey(turnId, messageId)}`;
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

  function getInteractionMaterialModelIdentity(model: ModelSummary | null): string {
    const profile = model?.semantic_axis_profile;
    return [
      model?.model_path ?? "",
      profile?.profile_id ?? "",
      profile?.revision ?? 0,
      profile?.source_hash ?? "",
      model?.motion_material_catalog?.source_hash ?? "",
    ].join(":");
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
    playbackClockReader: MotionPlaybackClockReader,
    assistantText: string,
    speechCues: readonly OutputSegmentSpeechCue[],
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
    const queuedMotionStarted =
      runtimeScheduler.handlePlaybackTimelineStarted(playbackClock);
    if (queuedMotionStarted) {
      return true;
    }

    const normalizedMessageId =
      typeof playbackClock.messageId === "string"
        ? playbackClock.messageId.trim()
        : "";
    if (!normalizedMessageId) {
      return false;
    }
    if (
      playbackClock.source !== "audio"
      || playbackClock.phase === "terminal"
    ) {
      return false;
    }
    if (!dependencies.canStartSpeechOnlyMotion(playbackClock.turnId, normalizedMessageId)) {
      return false;
    }
    const speechOnlyRequest = buildSpeechOnlyMotionRequest(
      dependencies.getSelectedModel(),
    );
    if (!speechOnlyRequest) {
      return false;
    }

    const key = buildSegmentKey(playbackClock.turnId, normalizedMessageId);
    const cached = getPreparedSemanticMotion(key);
    const prepared = cached?.payload === null && cached.assistantText === assistantText
      && cached.speechCueKey === buildSpeechCueKey(speechCues)
      ? cached.prepared
      : null;
    discardPreparedSemanticMotion(key);
    const started = startSpeechOnlyMotionRequest(
      speechOnlyRequest,
      withPlaybackClockOrigin({
        messageId: normalizedMessageId,
        turnId: playbackClock.turnId,
        assistantText,
        speechCues,
        playbackTurnId: playbackClock.turnId,
        playbackOrigin: "conversation",
        startReason: "speech_only",
        motionSource: "speech_only",
        queuedDelayMs: 0,
        playbackClock,
        playbackClockReader,
      }, cached?.originMs ?? 0),
      motionStartDependencies,
      runtimeStateController,
      prepared,
    );
    if (!started) {
      const turnId = normalizeTurnId(playbackClock.turnId);
      if (!turnId) {
        throw new Error("Speech-only motion rejection requires a turnId.");
      }
      dependencies.onMotionRejected({
        turnId,
        messageId: normalizedMessageId,
        reason: state.lastCompileReason || "speech_only_motion_start_failed",
      });
    }
    return started;
  }

  function preparePlaybackTimeline(
    playbackClock: MotionPlaybackClockContext,
    assistantText: string,
    speechCues: readonly OutputSegmentSpeechCue[],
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
    const key = buildSegmentKey(playbackClock.turnId, normalizedMessageId);
    const preparation = runtimeScheduler.getPendingPayloadForTimeline(playbackClock);
    let payload: Extract<NormalizedMotionPayload, { kind: "semantic_intent" }> | null = null;
    let speechOnlyRequest: SpeechOnlyMotionRequest | null = null;
    let context: StartPayloadContext;
    let source: "queued_motion" | "speech_only";

    if (preparation) {
      if (preparation.payload.kind !== "semantic_intent") {
        return { status: "prepared", source: "queued_motion" };
      }
      payload = preparation.payload;
      context = {
        ...preparation.context,
        assistantText,
        speechCues,
      };
      source = "queued_motion";
    } else {
      if (!dependencies.canStartSpeechOnlyMotion(playbackClock.turnId, normalizedMessageId)) {
        return {
          status: "not_applicable",
          reason: "speech_only_motion_not_required",
        };
      }
      speechOnlyRequest = buildSpeechOnlyMotionRequest(dependencies.getSelectedModel());
      if (!speechOnlyRequest) {
        return {
          status: "not_applicable",
          reason: "speech_only_motion_profile_unavailable",
        };
      }
      source = "speech_only";
      context = {
        messageId: normalizedMessageId,
        turnId: playbackClock.turnId,
        assistantText,
        speechCues,
        playbackTurnId: playbackClock.turnId,
        playbackOrigin: "conversation",
        startReason: "speech_only_preparing",
        motionSource: "speech_only",
        queuedDelayMs: 0,
        playbackClock,
      };
    }

    const durationMs = Math.round(audioDurationMs);
    const selectedModel = dependencies.getSelectedModel();
    const selectedModelPath = selectedModel?.model_path.trim() ?? "";
    const selectedProfile = selectedModel?.semantic_axis_profile ?? null;
    const cached = getPreparedSemanticMotion(key);
    const speechCueKey = buildSpeechCueKey(speechCues);
    if (
      cached
      && cached.payload === payload
      && cached.durationMs === durationMs
      && cached.assistantText === assistantText
      && cached.speechCueKey === speechCueKey
      && cached.prepared.modelPath === selectedModelPath
      && selectedProfile !== null
      && cached.prepared.profileId === selectedProfile.profile_id
      && cached.prepared.profileRevision === selectedProfile.revision
      && cached.prepared.profileSourceHash === selectedProfile.source_hash
    ) {
      return { status: "prepared", source };
    }

    const originMs = playbackClock.source === "audio" ? playbackClock.currentTimeMs : 0;
    context = withPlaybackClockOrigin(context, originMs);
    const prepared = source === "speech_only"
      ? prepareSpeechOnlyMotionRequest(
          speechOnlyRequest as SpeechOnlyMotionRequest,
          context,
          motionStartDependencies,
          runtimeStateController,
        )
      : prepareSemanticMotionPayload(
          payload as Extract<NormalizedMotionPayload, { kind: "semantic_intent" }>,
          context,
          motionStartDependencies,
          runtimeStateController,
        );
    if (!prepared) {
      discardPreparedSemanticMotion(key);
      const reason = state.lastCompileReason || "motion_preparation_failed";
      if (source === "queued_motion") {
        runtimeScheduler.failPendingPayloadForSegment(
          playbackClock.turnId,
          normalizedMessageId,
          reason,
        );
      } else {
        const turnId = normalizeTurnId(playbackClock.turnId);
        if (!turnId) {
          throw new Error("Speech-only motion preparation failure requires a turnId.");
        }
        dependencies.onMotionRejected({
          turnId,
          messageId: normalizedMessageId,
          reason,
        });
      }
      return {
        status: "failed",
        reason,
        source,
      };
    }
    rememberPreparedSemanticMotion(key, {
      payload,
      durationMs,
      originMs,
      assistantText,
      speechCueKey,
      prepared,
    });
    return { status: "prepared", source };
  }

  function startCompiledPreviewPlan(
    plan: MotionPlanPayload,
    semanticMotion: CompiledSemanticMotion,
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
        payloadKind: "compiled_semantic_motion",
        executionKind: "parameter_plan",
        diagnostics: semanticMotion.diagnostics,
        semanticMotion,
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
      setState("failed", state.lastCompileReason, semanticMotion.diagnostics);
      return false;
    }
    if (!notifiedStarted) {
      state.lastCompileReason = "motion_player_started_without_run_id";
      setState("failed", state.lastCompileReason, semanticMotion.diagnostics);
      return false;
    }
    setState("playing", "动作预览播放中。", semanticMotion.diagnostics);
    return true;
  }

  function previewCompiledSemanticMotion(
    semanticMotion: CompiledSemanticMotion,
    requestId: string,
  ): boolean {
    const selectedModel = dependencies.getSelectedModel();
    if (!selectedModel) {
      state.lastCompileReason = "missing_selected_model";
      return false;
    }
    const result = compileModelParameterPlan(
      semanticMotion,
      {
        model: selectedModel,
        source: "manual_preview",
        settings: dependencies.getSettings(),
        samplingIdentity: {
          turnId: `manual-preview:${requestId.trim()}`,
          messageId: requestId.trim(),
        },
      },
    );
    state.lastCompileReason = result.reason;
    state.lastCompileDiagnostics = result.diagnostics;
    if (!result.ok || !result.plan) {
      return false;
    }
    return startCompiledPreviewPlan(result.plan, semanticMotion, requestId);
  }

  function previewMotionIntent(payload: NormalizedMotionPayload, requestId: string): boolean {
    if (activePlaybackRun?.origin === "conversation" || state.pendingCount > 0) {
      state.lastCompileReason = "manual_preview_rejected_conversation_motion_active";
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
    semanticMotion: CompiledSemanticMotion,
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
      state.lastCompileDiagnostics = semanticMotion.diagnostics;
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
      state.lastCompileDiagnostics = semanticMotion.diagnostics;
      return false;
    }
    state.lastCompileReason = "";
    state.lastCompileDiagnostics = semanticMotion.diagnostics;
    return startCompiledPreviewPlan(parsed.value, semanticMotion, requestId);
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
      continuityEnvelope = null;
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
      continuityEnvelope = null;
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
    clearPreparedSemanticMotions();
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
    discardPreparedSemanticMotion(buildSegmentKey(turnId, messageId));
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
    discardPreparedSemanticMotion(buildSegmentKey(turnId, messageId));
    if (activePlaybackRun?.turnId !== normalizeTurnId(turnId)
      || activePlaybackRun.messageId !== messageId.trim()) return false;
    // Keep the run, plan and response state alive until it drains or a new plan
    // inherits its parameter offsets and velocity through the existing mixer.
    return dependencies.releasePlan();
  }

  return {
    state: readonly(state),
    ingestNormalizedPayload,
    startIdleMotion,
    releaseIdleMotion,
    startPreAction,
    cancelPreAction,
    handoffPreAction,
    acceptMaterialRecipe,
    cancelMaterialRecipes,
    handleInteractionMaterialSegmentStarted,
    handleInteractionMaterialSegmentTerminal,
    preparePlaybackTimeline,
    handlePlaybackTimelineStarted,
    previewCompiledSemanticMotion,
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
