import type { NormalizedMotionPayload } from "../../types/motion.js";
import type { IdleParameterPlanTerminalEvent } from "../../types/direct-parameter-plan.js";
import type { MotionPlanPayload } from "../../types/protocol.js";
import { parseSemanticParameterPlan } from "../planParser.js";
import { MAX_IDLE_MOTION_STEPS, MAX_MOTION_DURATION_MS } from "../constants.js";

export type AmbientActionSource = "local" | "material_composition" | "model_passive";

export interface AmbientActionMetadata {
  recipeId?: string;
  templateId?: string;
  seed?: string;
  fragmentIds?: readonly string[];
  atomIds?: readonly string[];
  diagnostics?: readonly string[];
}

export interface AmbientActionContext {
  connectionReady: boolean;
  modelReady: boolean;
  ambientMotionEnabled: boolean;
  audioPlaying: boolean;
  speechInputActive: boolean;
  conversationPreparing: boolean;
  conversationActive: boolean;
  manualPreviewActive: boolean;
}

export interface AmbientActionCandidate {
  id: string;
  source: AmbientActionSource;
  motion: NormalizedMotionPayload;
  parameterPlan?: MotionPlanPayload;
  expiresAt: number;
  metadata?: AmbientActionMetadata;
}

export type AmbientActionRejectionReason =
  | "ambient_action_id_missing"
  | "ambient_action_expired"
  | "ambient_action_kind_invalid"
  | "ambient_action_resource_forbidden"
  | "ambient_action_steps_invalid"
  | "ambient_action_parameter_plan_invalid"
  | "ambient_action_disconnected"
  | "ambient_action_model_unavailable"
  | "ambient_action_disabled"
  | "ambient_action_audio_active"
  | "ambient_action_microphone_active"
  | "ambient_action_conversation_preparing"
  | "ambient_action_conversation_active"
  | "ambient_action_manual_preview_active"
  | "ambient_action_already_active"
  | "ambient_action_start_failed";

export type AmbientActionDecision =
  | {
    accepted: true;
    candidateId: string;
    source: AmbientActionSource;
    durationMs: number;
  }
  | {
    accepted: false;
    candidateId: string;
    source: AmbientActionSource;
    reason: AmbientActionRejectionReason;
  };

export type AmbientActionLifecycleEvent = {
  phase: "admitted" | "released" | "failed" | "rejected";
  candidateId: string;
  source: AmbientActionSource;
  atMs: number;
  durationMs?: number;
  reason?: string;
  terminalStatus?: IdleParameterPlanTerminalEvent["status"];
  metadata?: AmbientActionMetadata;
  emotionLabel?: string;
  motion?: NormalizedMotionPayload;
  parameterPlan?: MotionPlanPayload;
};

export interface AmbientActionDirectorDependencies {
  getContext: () => AmbientActionContext;
  start: (
    candidate: AmbientActionCandidate,
    onTerminal: (event: IdleParameterPlanTerminalEvent) => void,
  ) => { durationMs: number } | null;
  release: (candidateId: string, reason: string) => void;
  now?: () => number;
  onDecision?: (decision: AmbientActionDecision) => void;
  onLifecycleEvent?: (event: AmbientActionLifecycleEvent) => void;
}

export interface AmbientActionDirector {
  admit(candidate: AmbientActionCandidate): AmbientActionDecision;
  reconcile(): void;
  releaseAll(reason: string): void;
  dispose(): void;
}

interface ActiveAmbientAction {
  candidate: AmbientActionCandidate;
  startedAtMs: number;
  releaseRequested: boolean;
  releaseReason: string | null;
}

const AMBIENT_ACTION_MIN_DURATION_MS = 300;
const AMBIENT_ACTION_DEFAULT_DURATION_MS = 3_000;
const AMBIENT_ACTION_MAX_DURATION_MS = MAX_MOTION_DURATION_MS;
const AMBIENT_SOURCE_PRIORITY: Record<AmbientActionSource, number> = {
  local: 20,
  material_composition: 26,
  model_passive: 32,
};

export function createAmbientActionDirector(
  dependencies: AmbientActionDirectorDependencies,
): AmbientActionDirector {
  const now = dependencies.now ?? (() => Date.now());
  const active = new Map<string, ActiveAmbientAction>();
  let disposed = false;

  function emit(decision: AmbientActionDecision): AmbientActionDecision {
    try {
      dependencies.onDecision?.(decision);
    } catch (error) {
      console.warn("[AmbientActionDirector] decision observer failed.", error);
    }
    return decision;
  }

  function emitLifecycle(event: AmbientActionLifecycleEvent): void {
    try {
      dependencies.onLifecycleEvent?.(event);
    } catch (error) {
      console.warn("[AmbientActionDirector] lifecycle observer failed.", error);
    }
  }

  function getEmotionLabel(candidate: AmbientActionCandidate): string | undefined {
    return candidate.motion.kind === "semantic_intent"
      ? candidate.motion.intent.emotion_label || undefined
      : undefined;
  }

  function reject(
    candidate: AmbientActionCandidate,
    reason: AmbientActionRejectionReason,
  ): AmbientActionDecision {
    emitLifecycle({
      phase: "rejected",
      candidateId: candidate.id.trim(),
      source: candidate.source,
      atMs: now(),
      reason,
      metadata: candidate.metadata,
      emotionLabel: getEmotionLabel(candidate),
    });
    return emit({
      accepted: false,
      candidateId: candidate.id.trim(),
      source: candidate.source,
      reason,
    });
  }

  function releaseAll(reason: string): void {
    for (const [candidateId, entry] of active) {
      if (entry.releaseRequested) continue;
      entry.releaseRequested = true;
      entry.releaseReason = reason;
      try {
        dependencies.release(candidateId, reason);
      } catch (error) {
        console.warn("[AmbientActionDirector] release observer failed.", {
          candidateId,
          reason,
          error,
        });
      }
    }
  }

  function finish(
    candidateId: string,
    terminal: IdleParameterPlanTerminalEvent,
  ): void {
    const entry = active.get(candidateId);
    if (!entry) return;
    if (terminal.actionId !== candidateId) {
      console.error("[AmbientActionDirector] idle plan terminal identity mismatch.", {
        candidateId,
        terminalActionId: terminal.actionId,
      });
      terminal = {
        ...terminal,
        actionId: candidateId,
        status: "failed",
        reason: "ambient_action_terminal_identity_mismatch",
      };
    }
    active.delete(candidateId);
    const stoppedReason = terminal.reason || entry.releaseReason || "ambient_action_stopped";
    emitLifecycle({
      phase: terminal.status === "failed" || terminal.status === "rejected"
        ? "failed"
        : "released",
      candidateId,
      source: entry.candidate.source,
      atMs: now(),
      durationMs: Math.max(0, now() - entry.startedAtMs),
      reason: terminal.status === "completed"
        ? "ambient_action_completed"
        : stoppedReason,
      terminalStatus: terminal.status,
      metadata: entry.candidate.metadata,
      emotionLabel: getEmotionLabel(entry.candidate),
      motion: entry.candidate.motion,
      parameterPlan: entry.candidate.parameterPlan,
    });
  }

  function reconcile(): void {
    if (disposed) {
      return;
    }

    const context = dependencies.getContext();
    const contextReason = getContextRejectionReason(context);
    // A PTT press explicitly requests attention. Conversation playback and
    // previews can still blend with an existing ambient contribution.
    if (shouldReleaseForContext(contextReason) && active.size > 0) {
      releaseAll(contextReason === "ambient_action_microphone_active" ? contextReason : "ambient_context_changed");
    }
  }

  function admit(candidate: AmbientActionCandidate): AmbientActionDecision {
    if (disposed) {
      return reject(candidate, "ambient_action_start_failed");
    }

    reconcile();
    const candidateId = candidate.id.trim();
    if (!candidateId) {
      return reject(candidate, "ambient_action_id_missing");
    }
    const currentTime = now();
    if (!Number.isFinite(candidate.expiresAt) || candidate.expiresAt <= currentTime) {
      return reject(candidate, "ambient_action_expired");
    }
    if (candidate.motion.kind !== "semantic_intent") {
      return reject(candidate, "ambient_action_kind_invalid");
    }
    const intent = candidate.motion.intent;
    if (intent.motion_resource_id || intent.expression_resource_id) {
      return reject(candidate, "ambient_action_resource_forbidden");
    }
    if (
      !intent.motion_steps
      || intent.motion_steps.length < 1
      || intent.motion_steps.length > MAX_IDLE_MOTION_STEPS
    ) {
      return reject(candidate, "ambient_action_steps_invalid");
    }
    if (
      (candidate.source === "material_composition" && !candidate.parameterPlan)
      || (candidate.source !== "material_composition" && candidate.parameterPlan)
    ) {
      return reject(candidate, "ambient_action_parameter_plan_invalid");
    }
    if (candidate.parameterPlan) {
      const plan = parseSemanticParameterPlan(candidate.parameterPlan);
      if (
        candidate.source !== "material_composition"
        || !plan.ok
        || plan.value.mode !== "idle"
        || plan.value.model_id !== intent.model_id
        || plan.value.profile_id !== intent.profile_id
        || plan.value.profile_revision !== intent.profile_revision
        || !plan.value.parameters.some((parameter) =>
          (parameter.keyframes?.length ?? 0) > 2)
      ) {
        return reject(candidate, "ambient_action_parameter_plan_invalid");
      }
    }

    const contextReason = getContextRejectionReason(dependencies.getContext());
    if (contextReason) {
      return reject(candidate, contextReason);
    }

    if (active.has(candidateId)) {
      return reject(candidate, "ambient_action_already_active");
    }
    const activeEntry = [...active.values()].find((entry) => !entry.releaseRequested);
    if (
      activeEntry
      && AMBIENT_SOURCE_PRIORITY[candidate.source]
        <= AMBIENT_SOURCE_PRIORITY[activeEntry.candidate.source]
    ) {
      return reject(candidate, "ambient_action_already_active");
    }

    const normalizedCandidate: AmbientActionCandidate = {
      ...candidate,
      id: candidateId,
    };
    let started: { durationMs: number } | null = null;
    let registered = false;
    let pendingTerminal: IdleParameterPlanTerminalEvent | null = null;
    try {
      started = dependencies.start(normalizedCandidate, (event) => {
        if (!registered) {
          pendingTerminal = event;
          return;
        }
        finish(candidateId, event);
      });
    } catch (error) {
      console.warn("[AmbientActionDirector] candidate start failed.", {
        candidateId,
        source: candidate.source,
        error,
      });
    }
    if (!started || !Number.isFinite(started.durationMs) || started.durationMs <= 0) {
      return reject(normalizedCandidate, "ambient_action_start_failed");
    }

    const durationMs = clampDuration(started.durationMs);
    const startedAtMs = now();
    active.set(candidateId, {
      candidate: normalizedCandidate,
      startedAtMs,
      releaseRequested: false,
      releaseReason: null,
    });
    registered = true;
    emitLifecycle({
      phase: "admitted",
      candidateId,
      source: normalizedCandidate.source,
      atMs: startedAtMs,
      durationMs,
      metadata: normalizedCandidate.metadata,
      emotionLabel: getEmotionLabel(normalizedCandidate),
      motion: normalizedCandidate.motion,
      parameterPlan: normalizedCandidate.parameterPlan,
    });
    if (activeEntry) {
      activeEntry.releaseRequested = true;
      activeEntry.releaseReason = "ambient_action_preempted_by_higher_priority";
      try {
        dependencies.release(
          activeEntry.candidate.id,
          "ambient_action_preempted_by_higher_priority",
        );
      } catch (error) {
        console.warn("[AmbientActionDirector] preempted action release failed.", {
          candidateId: activeEntry.candidate.id,
          error,
        });
      }
    }
    if (pendingTerminal) finish(candidateId, pendingTerminal);
    return emit({
      accepted: true,
      candidateId,
      source: candidate.source,
      durationMs,
    });
  }

  function releaseAllActiveActions(reason: string): void {
    if (disposed) {
      return;
    }
    releaseAll(reason);
  }

  function dispose(): void {
    if (disposed) {
      return;
    }
    releaseAllActiveActions("ambient_director_disposed");
    disposed = true;
  }

  return {
    admit,
    reconcile,
    releaseAll: releaseAllActiveActions,
    dispose,
  };
}

function isContextAdmissible(context: AmbientActionContext): boolean {
  return getContextRejectionReason(context) === null;
}

function shouldReleaseForContext(
  reason: AmbientActionRejectionReason | null,
): boolean {
  return reason === "ambient_action_disconnected"
    || reason === "ambient_action_model_unavailable"
    || reason === "ambient_action_disabled"
    || reason === "ambient_action_microphone_active";
}

export function isAmbientActionContextAdmissible(context: AmbientActionContext): boolean {
  return isContextAdmissible(context);
}

function getContextRejectionReason(
  context: AmbientActionContext,
): AmbientActionRejectionReason | null {
  if (!context.connectionReady) {
    return "ambient_action_disconnected";
  }
  if (!context.modelReady) {
    return "ambient_action_model_unavailable";
  }
  if (!context.ambientMotionEnabled) {
    return "ambient_action_disabled";
  }
  if (context.speechInputActive) {
    return "ambient_action_microphone_active";
  }
  if (context.audioPlaying) {
    return "ambient_action_audio_active";
  }
  if (context.conversationPreparing) {
    return "ambient_action_conversation_preparing";
  }
  if (context.conversationActive) {
    return "ambient_action_conversation_active";
  }
  if (context.manualPreviewActive) {
    return "ambient_action_manual_preview_active";
  }
  return null;
}

function clampDuration(value: number | null | undefined): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return AMBIENT_ACTION_DEFAULT_DURATION_MS;
  }
  return Math.max(
    AMBIENT_ACTION_MIN_DURATION_MS,
    Math.min(AMBIENT_ACTION_MAX_DURATION_MS, Math.round(value)),
  );
}
