import {
  SCHEMA_MOTION_INTENT_V4,
  type ModelSummary,
  type MotionAxisValueStep,
  type NormalizedSemanticMotionIntent,
} from "../../types/protocol.js";
import type { SemanticAxisDefinition, SemanticAxisProfile } from "../../types/semantic-axis-profile.js";
import type { ModelEngineSettings } from "../settings.js";
import {
  MATERIAL_COMPOSITION_RECIPES,
  type MaterialCompositionRecipeId,
} from "../composer/materialMotionComposer.js";
import { prepareMaterialMotionAction } from "../composer/materialMotionAction.js";
import {
  isAmbientActionContextAdmissible,
  type AmbientActionCandidate,
  type AmbientActionContext,
  type AmbientActionDirector,
} from "./ambientActionDirector.js";
import {
  IDLE_REACTION_ACTIONS,
  type ReactionActionTemplate,
} from "./reactionActionCatalog.js";

type AmbientScheduleHandle = ReturnType<typeof setTimeout>;

export interface AmbientActionSchedulerDependencies {
  getContext: () => AmbientActionContext;
  getModel: () => ModelSummary | null;
  getSettings: () => ModelEngineSettings;
  director: Pick<AmbientActionDirector, "admit" | "reconcile">;
  now?: () => number;
  schedule?: (callback: () => void, delayMs: number) => AmbientScheduleHandle;
  cancelSchedule?: (handle: AmbientScheduleHandle) => void;
}

export interface AmbientActionScheduler {
  start(): void;
  nudge(): void;
  acceptMaterialRecipe(
    recipeId: MaterialCompositionRecipeId,
    messageId: string,
    expiresAt: number,
  ): Promise<boolean>;
  dispose(): void;
}

interface PendingMaterialRecipeSelection {
  recipeId: MaterialCompositionRecipeId;
  messageId: string;
  expiresAt: number;
}

// Automatic idle gestures stay lateral. Pitch, vertical gaze and breath accents
// belong to explicit reactions or the continuous Cubism base effects.
const IDLE_AXIS_IDS: readonly string[] = [
  "head_yaw", "head_roll", "body_yaw", "body_roll", "gaze_x",
];
const MATERIAL_RECIPE_IDS: readonly MaterialCompositionRecipeId[] = [
  "calm_companion", "speech_gap",
];

const INITIAL_DELAY_MS = 1_500;
const NUDGE_DELAY_MS = 250;
const BLOCKED_RETRY_MS = 2_500;
const ACTIVE_RETRY_MS = 1_000;
const FAILED_RETRY_MS = 3_500;
const ACTION_GAP_MS = 1_800;
const LOCAL_MIN_INTERVAL_MS = 5_000;
const MATERIAL_COOLDOWN_MS = 30_000;
const MATERIAL_EVERY_ACCEPTED_ACTIONS = 3;

export function createAmbientActionScheduler(
  dependencies: AmbientActionSchedulerDependencies,
): AmbientActionScheduler {
  const now = dependencies.now ?? (() => Date.now());
  const schedule = dependencies.schedule ?? ((callback, delayMs) => setTimeout(callback, delayMs));
  const cancelSchedule = dependencies.cancelSchedule ?? ((handle) => clearTimeout(handle));
  let running = false;
  let disposed = false;
  let scheduledHandle: AmbientScheduleHandle | null = null;
  let scheduledDueAt = 0;
  let attemptInFlight = false;
  let actionSequence = 0;
  let acceptedActionCount = 0;
  let lastMaterialAttemptAt = Number.NEGATIVE_INFINITY;
  let lastMaterialRecipe: MaterialCompositionRecipeId | null = null;
  let pendingMaterialRecipe: PendingMaterialRecipeSelection | null = null;
  let modelIdentity = "";

  function clearScheduledAttempt(): void {
    if (scheduledHandle === null) {
      return;
    }
    cancelSchedule(scheduledHandle);
    scheduledHandle = null;
    scheduledDueAt = 0;
  }

  function scheduleAfter(delayMs: number): void {
    if (!running || disposed) {
      return;
    }
    const dueAt = now() + Math.max(0, Math.round(delayMs));
    if (scheduledHandle !== null && scheduledDueAt <= dueAt) {
      return;
    }
    clearScheduledAttempt();
    scheduledDueAt = dueAt;
    scheduledHandle = schedule(() => {
      scheduledHandle = null;
      scheduledDueAt = 0;
      void attemptAction();
    }, Math.max(0, dueAt - now()));
  }

  function start(): void {
    if (disposed || running) {
      return;
    }
    running = true;
    console.info("[AmbientActionScheduler] started.");
    scheduleAfter(INITIAL_DELAY_MS);
  }

  function nudge(): void {
    if (!running || disposed || attemptInFlight) {
      return;
    }
    scheduleAfter(NUDGE_DELAY_MS);
  }

  function dispose(): void {
    if (disposed) {
      return;
    }
    running = false;
    clearScheduledAttempt();
    pendingMaterialRecipe = null;
    disposed = true;
  }

  function finishAttempt(): void {
    attemptInFlight = false;
    if (!running || disposed) {
      pendingMaterialRecipe = null;
      return;
    }

    const pending = pendingMaterialRecipe;
    pendingMaterialRecipe = null;
    if (!pending || now() >= pending.expiresAt) {
      return;
    }

    void acceptMaterialRecipe(pending.recipeId, pending.messageId, pending.expiresAt);
  }

  async function acceptMaterialRecipe(
    recipeId: MaterialCompositionRecipeId,
    messageId: string,
    expiresAt: number,
  ): Promise<boolean> {
    if (!running || disposed || now() >= expiresAt) {
      return false;
    }
    if (attemptInFlight) {
      // Keep the newest unexpired state-based selection while the scheduler is busy.
      pendingMaterialRecipe = { recipeId, messageId, expiresAt };
      return true;
    }

    attemptInFlight = true;
    try {
      dependencies.director.reconcile();
      if (!isAmbientActionContextAdmissible(dependencies.getContext())) {
        return false;
      }
      const model = dependencies.getModel();
      if (!model) {
        return false;
      }
      const currentModelIdentity = syncModelIdentity(model);
      const candidate = await createMaterialCandidate({
        model,
        recipeId,
        id: `ambient:material_composition:${messageId}`,
        seed: `ambient-material:${model.name}:${messageId}`,
        expiresAt,
      });
      if (!candidate || !running || disposed || now() >= expiresAt) {
        return false;
      }
      const currentModel = dependencies.getModel();
      if (!currentModel || getModelIdentity(currentModel) !== currentModelIdentity) {
        return false;
      }

      const decision = dependencies.director.admit(candidate);
      if (!decision.accepted) {
        return false;
      }
      lastMaterialAttemptAt = now();
      recordAccepted(candidate);
      clearScheduledAttempt();
      scheduleAfter(getNextAttemptDelay(decision.durationMs));
      return true;
    } catch (error) {
      console.warn("[AmbientActionScheduler] selected material recipe failed.", {
        recipeId,
        messageId,
        error,
      });
      return false;
    } finally {
      finishAttempt();
    }
  }

  async function attemptAction(): Promise<void> {
    if (!running || disposed) {
      return;
    }
    if (attemptInFlight) {
      scheduleAfter(BLOCKED_RETRY_MS);
      return;
    }
    attemptInFlight = true;
    try {
      dependencies.director.reconcile();
      if (!isAmbientActionContextAdmissible(dependencies.getContext())) {
        scheduleAfter(BLOCKED_RETRY_MS);
        return;
      }

      const model = dependencies.getModel();
      if (!model) {
        scheduleAfter(BLOCKED_RETRY_MS);
        return;
      }

      const currentModelIdentity = syncModelIdentity(model);

      const currentTime = now();
      const sequence = ++actionSequence;
      const materialRecipe = shouldUseMaterial(model, currentTime)
        ? selectMaterialRecipe(sequence)
        : null;
      if (materialRecipe) {
        lastMaterialAttemptAt = currentTime;
      }
      const materialCandidate = materialRecipe
        ? await createMaterialCandidate({
          model,
          recipeId: materialRecipe,
          id: `ambient:material_composition:${sequence}`,
          seed: `ambient-material:${model.name}:${sequence}`,
        })
        : null;
      if (!running || disposed) return;

      const currentModel = dependencies.getModel();
      if (!currentModel || getModelIdentity(currentModel) !== currentModelIdentity) {
        scheduleAfter(BLOCKED_RETRY_MS);
        return;
      }
      const candidate = materialCandidate
        ?? createLocalCandidate(currentModel, now(), sequence);
      if (!candidate) {
        scheduleAfter(FAILED_RETRY_MS);
        return;
      }

      const decision = dependencies.director.admit(candidate);
      if (decision.accepted) {
        console.info("[AmbientActionScheduler] idle action admitted.", {
          candidateId: candidate.id,
          source: candidate.source,
          durationMs: decision.durationMs,
          durationHintMs: candidate.motion.kind === "semantic_intent"
            ? candidate.motion.intent.duration_hint_ms ?? null
            : null,
        });
        recordAccepted(candidate);
        scheduleAfter(getNextAttemptDelay(decision.durationMs));
        return;
      }

      if (
        candidate.source === "material_composition"
        && (decision.reason === "ambient_action_start_failed"
          || decision.reason === "ambient_action_parameter_plan_invalid")
      ) {
        const fallbackSequence = ++actionSequence;
        const fallback = createLocalCandidate(currentModel, now(), fallbackSequence);
        if (fallback) {
          const fallbackDecision = dependencies.director.admit(fallback);
          if (fallbackDecision.accepted) {
            recordAccepted(fallback);
            scheduleAfter(getNextAttemptDelay(fallbackDecision.durationMs));
            return;
          }
        }
      }
      scheduleAfter(decision.reason === "ambient_action_already_active"
        ? ACTIVE_RETRY_MS
        : FAILED_RETRY_MS);
    } catch (error) {
      console.warn("[AmbientActionScheduler] idle action attempt failed.", error);
      scheduleAfter(FAILED_RETRY_MS);
    } finally {
      finishAttempt();
    }
  }

  function shouldUseMaterial(model: ModelSummary, currentTime: number): boolean {
    const catalog = model.motion_material_catalog;
    if (
      !catalog
      || catalog.summary.ambient_fragment_count < 1
      || catalog.summary.ambient_atom_count < 1
    ) {
      return false;
    }
    if (currentTime - lastMaterialAttemptAt < MATERIAL_COOLDOWN_MS) {
      return false;
    }
    return acceptedActionCount > 0
      && acceptedActionCount % MATERIAL_EVERY_ACCEPTED_ACTIONS === 0;
  }

  async function createMaterialCandidate(options: {
    model: ModelSummary;
    recipeId: MaterialCompositionRecipeId;
    id: string;
    seed: string;
    expiresAt?: number;
  }): Promise<AmbientActionCandidate | null> {
    let result: Awaited<ReturnType<typeof prepareMaterialMotionAction>>;
    try {
      result = await prepareMaterialMotionAction({
        model: options.model,
        recipeId: options.recipeId,
        seed: options.seed,
        allowedAxisIds: IDLE_AXIS_IDS,
        settings: dependencies.getSettings(),
        actionId: options.id,
        pacing: "ambient",
      });
    } catch (error) {
      console.warn("[AmbientActionScheduler] material plan compilation failed.", {
        recipeId: options.recipeId,
        error,
      });
      return null;
    }
    if (!result.ok) {
      console.debug("[AmbientActionScheduler] material composition unavailable.", {
        recipeId: options.recipeId,
        reason: result.reason,
      });
      return null;
    }
    return {
      id: options.id,
      source: "material_composition",
      motion: {
        kind: "semantic_intent",
        intent: result.intent,
      },
      parameterPlan: result.parameterPlan,
      expiresAt: Math.min(
        options.expiresAt ?? Number.POSITIVE_INFINITY,
        now() + getCandidateLifetime(result.intent),
      ),
      metadata: {
        recipeId: result.recipeId,
        seed: String(options.seed),
        fragmentIds: result.fragmentIds,
        atomIds: result.atomIds,
        diagnostics: result.diagnostics,
      },
    };
  }

  function createLocalCandidate(
    model: ModelSummary,
    currentTime: number,
    sequence: number,
  ): AmbientActionCandidate | null {
    const profile = model.semantic_axis_profile;
    if (!profile) {
      return null;
    }
    const template = IDLE_REACTION_ACTIONS[sequence % IDLE_REACTION_ACTIONS.length];
    const intent = buildReactionMotionIntent(profile, template, sequence, IDLE_AXIS_IDS);
    if (!intent) {
      return null;
    }
    return {
      id: `ambient:local:${template.id}:${sequence}`,
      source: "local",
      motion: { kind: "semantic_intent", intent },
      expiresAt: currentTime + getCandidateLifetime(intent),
      metadata: {
        templateId: template.id,
        diagnostics: [
          `axis_count:${Object.keys(intent.motion_steps[1].axis_values).length}`,
          `duration_ms:${intent.duration_hint_ms}`,
        ],
      },
    };
  }

  function recordAccepted(candidate: AmbientActionCandidate): void {
    acceptedActionCount += 1;
    if (candidate.source === "material_composition") {
      const recipeTag = candidate.motion.kind === "semantic_intent"
        ? candidate.motion.intent.intent_tags?.find((tag) => tag in MATERIAL_COMPOSITION_RECIPES)
        : undefined;
      lastMaterialRecipe = (recipeTag as MaterialCompositionRecipeId | undefined) ?? null;
    }
  }

  function selectMaterialRecipe(sequence: number): MaterialCompositionRecipeId {
    const offset = sequence % MATERIAL_RECIPE_IDS.length;
    const selected = MATERIAL_RECIPE_IDS[offset];
    if (selected !== lastMaterialRecipe || MATERIAL_RECIPE_IDS.length === 1) {
      return selected;
    }
    return MATERIAL_RECIPE_IDS[(offset + 1) % MATERIAL_RECIPE_IDS.length];
  }

  function getNextAttemptDelay(durationMs: number): number {
    return Math.max(LOCAL_MIN_INTERVAL_MS, Math.round(durationMs) + ACTION_GAP_MS);
  }

  function getModelIdentity(model: ModelSummary): string {
    return [
      model.name,
      model.semantic_axis_profile?.profile_id ?? "",
      model.semantic_axis_profile?.revision ?? 0,
      model.semantic_axis_profile?.source_hash ?? "",
      model.motion_material_catalog?.source_hash ?? "",
    ].join(":");
  }

  function syncModelIdentity(model: ModelSummary): string {
    const identity = getModelIdentity(model);
    if (identity !== modelIdentity) {
      modelIdentity = identity;
      actionSequence = 0;
      acceptedActionCount = 0;
      lastMaterialAttemptAt = Number.NEGATIVE_INFINITY;
      lastMaterialRecipe = null;
    }
    return identity;
  }

  return { start, nudge, acceptMaterialRecipe, dispose };
}

export function buildReactionMotionIntent(
  profile: SemanticAxisProfile,
  template: ReactionActionTemplate,
  sequence = 0,
  allowedAxisIds: readonly string[] = template.axisIds,
): Extract<NormalizedSemanticMotionIntent, { motion_steps: MotionAxisValueStep[] }> | null {
  const axes = selectLocalAxes(profile.axes, template, sequence, allowedAxisIds);
  if (axes.length === 0) {
    return null;
  }
  const targetValues: Record<string, number> = {};
  const neutralValues: Record<string, number> = {};
  for (const [index, axis] of axes.entries()) {
    const direction = (sequence + index) % 2 === 0 ? 1 : -1;
    const target = buildTargetValue(axis, direction, template.intensityScale);
    if (target === null || target === axis.neutral) {
      continue;
    }
    targetValues[axis.id] = target;
    neutralValues[axis.id] = axis.neutral;
  }
  if (Object.keys(targetValues).length === 0) {
    return null;
  }

  const durationHintMs = template.durationMs + (sequence % 3) * 150;
  return {
    schema_version: SCHEMA_MOTION_INTENT_V4,
    profile_id: profile.profile_id,
    profile_revision: profile.revision,
    model_id: profile.model_id,
    mode: "idle",
    intent_tags: ["ambient", "local", template.id],
    emotion_label: template.emotionLabel,
    duration_hint_ms: durationHintMs,
    motion_steps: [
      { axis_values: neutralValues, duration_weight: 1 },
      { axis_values: targetValues, duration_weight: 2 },
      { axis_values: neutralValues, duration_weight: 1 },
    ],
  };
}

function selectLocalAxes(
  axes: readonly SemanticAxisDefinition[],
  template: ReactionActionTemplate,
  sequence: number,
  allowedAxisIds: readonly string[],
): SemanticAxisDefinition[] {
  const usable = axes
    .filter((axis) => axis.control_role === "primary"
      || axis.control_role === "hint"
      || axis.control_role === "ambient")
    .filter((axis) => axis.parameter_bindings.length > 0)
    .filter((axis) => allowedAxisIds.includes(axis.id) && template.axisIds.includes(axis.id))
    .filter((axis) => template.semanticGroups.includes(axis.semantic_group))
    .sort((left, right) => left.id.localeCompare(right.id));
  const selected: SemanticAxisDefinition[] = [];
  for (let index = 0; index < template.axisCount && usable.length > 0; index += 1) {
    const axis = usable[(sequence + index) % usable.length];
    if (!selected.some((item) => item.id === axis.id)) {
      selected.push(axis);
    }
  }
  return selected;
}

function buildTargetValue(
  axis: SemanticAxisDefinition,
  direction: 1 | -1,
  intensityScale: number,
): number | null {
  const lower = Math.max(axis.value_range[0], axis.strong_range[0]);
  const upper = Math.min(axis.value_range[1], axis.strong_range[1]);
  const room = direction > 0 ? upper - axis.neutral : axis.neutral - lower;
  if (!Number.isFinite(room) || room <= 0) {
    return null;
  }
  const delta = Math.max(1, Math.round(room * intensityScale));
  const target = axis.neutral + direction * delta;
  return Math.min(upper, Math.max(lower, target));
}

function getCandidateLifetime(intent: NormalizedSemanticMotionIntent): number {
  const duration = intent.duration_hint_ms;
  if (typeof duration !== "number" || !Number.isFinite(duration)) {
    return 6_000;
  }
  return Math.max(2_000, Math.round(duration) + 3_000);
}
