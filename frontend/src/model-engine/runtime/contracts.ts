import type { DesktopHistoryEntry } from "../../types/desktop.js";
import type {
  DirectParameterPlanTerminalEvent,
  MotionPlaybackStartResult,
} from "../../types/live2d-runtime.d.ts";
import type {
  MotionResourcePayload,
  ModelSummary,
  MotionPlanPayload,
  SemanticMotionIntent,
} from "../../types/protocol.js";
import type { MaterialCompositionRecipeId } from "../composer/materialMotionComposer.js";
import type {
  InboundPayloadContext,
  MotionPlaybackClockReader,
} from "../contracts.js";
import type { NormalizedMotionPayload } from "../../types/motion.js";
import type {
  CompileDiagnostics,
  CompiledSemanticMotion,
} from "../../types/compiledSemanticMotion.js";
import type { MotionFeedback } from "../compiler/contracts.js";
import type { ContinuityEnvelope } from "../compiler/performanceGovernor.js";
import type { ModelEngineSettings } from "../settings.js";
import type { SpeechOnlyMotionRequest } from "./speechOnlyMotion.js";
import type { InteractionSwayInput } from "../../types/live2d-runtime.d.ts";
import type {
  DirectParameterPlanClockReader,
  IdleParameterPlanTerminalCallback,
} from "../../types/live2d-runtime.d.ts";

export type ModelEngineStatus =
  | "idle"
  | "pending"
  | "compiling"
  | "playing"
  | "failed";

export type ModelEnginePlaybackOrigin = "conversation" | "manual_preview" | "pre_action";

export interface ModelEngineActivePlaybackRun {
  runId: string;
  origin: ModelEnginePlaybackOrigin;
  turnId: string | null;
  messageId: string;
  payloadKind: NormalizedMotionPayload["kind"] | "speech_only" | "compiled_semantic_motion";
}

export type ModelEnginePlaybackTerminalEvent = DirectParameterPlanTerminalEvent;

export interface InteractionMaterialLifecycleEvent {
  phase: "started" | "completed" | "stopped" | "failed";
  actionId: string;
  turnId: string;
  messageId: string;
  recipeId: MaterialCompositionRecipeId;
  reason?: string;
  fragmentIds?: readonly string[];
  atomIds?: readonly string[];
  intent?: SemanticMotionIntent;
  plan?: MotionPlanPayload;
}

export interface PlayPlanOptions {
  playbackClockReader?: MotionPlaybackClockReader | null;
  requiresPlaybackClock?: boolean;
  onStarted: (plan: MotionPlanPayload, runId: string) => void;
  onFinished?: (event: DirectParameterPlanTerminalEvent) => void;
}

export interface PlayMotionResourceOptions {
  playbackClockReader?: MotionPlaybackClockReader | null;
  requiresPlaybackClock?: boolean;
  onStarted: (motion: MotionResourcePayload, runId: string) => void;
  onFinished?: (event: DirectParameterPlanTerminalEvent) => void;
}

interface ModelEnginePlanStartedEventBase {
  model: ModelSummary | null;
  messageId: string;
  turnId: string | null;
  playbackTurnId: string | null;
  playbackOrigin: ModelEnginePlaybackOrigin;
  startReason: string;
  motionSource?: string | null;
  queuedDelayMs: number;
  payloadKind: NormalizedMotionPayload["kind"] | "speech_only" | "compiled_semantic_motion";
  diagnostics: CompileDiagnostics | null;
  playerMessage: string;
  /** SDK 分配给本次动作计划的唯一 runId，用于完成事件归属校验。 */
  runId: string;
}

export type ModelEnginePlanStartedEvent =
  | (ModelEnginePlanStartedEventBase & {
    payloadKind: "compiled_semantic_motion";
    executionKind: "parameter_plan";
    semanticMotion: CompiledSemanticMotion;
    plan: MotionPlanPayload;
    motion?: null;
  })
  | (ModelEnginePlanStartedEventBase & {
    payloadKind: "semantic_intent";
    executionKind: "parameter_plan";
    intent: SemanticMotionIntent;
    semanticMotion: CompiledSemanticMotion;
    plan: MotionPlanPayload;
    motion?: null;
  })
  | (ModelEnginePlanStartedEventBase & {
    payloadKind: "semantic_intent";
    executionKind: "motion_resource";
    intent: SemanticMotionIntent;
    motion: MotionResourcePayload;
    plan?: null;
    semanticMotion?: null;
  })
  | (ModelEnginePlanStartedEventBase & {
    payloadKind: "speech_only";
    executionKind: "parameter_plan";
    request: SpeechOnlyMotionRequest;
    semanticMotion: CompiledSemanticMotion;
    plan: MotionPlanPayload;
    motion?: null;
  });

export type ModelEngineHistoryRole =
  Extract<DesktopHistoryEntry["role"], "system" | "error">;

export interface MotionStartDependencies {
  getSelectedModel: () => ModelSummary | null;
  getSettings: () => Partial<ModelEngineSettings>;
  playPlan: (
    plan: unknown,
    model: ModelSummary | null,
    options: PlayPlanOptions,
  ) => MotionPlaybackStartResult;
  playMotionResource: (
    motion: MotionResourcePayload,
    model: ModelSummary | null,
    options: PlayMotionResourceOptions,
  ) => MotionPlaybackStartResult;
  getPlayerMessage?: () => string;
  getContinuityEnvelope?: () => ContinuityEnvelope | null;
  onPlanStarted: (event: ModelEnginePlanStartedEvent) => void;
  onMotionRejected: (event: {
    turnId: string;
    messageId: string;
    reason: string;
  }) => void;
  onCompileFailed?: (event: ModelEngineCompileFailedEvent) => void;
}

interface ModelEngineCompileFailedEventBase {
  model: ModelSummary | null;
  messageId: string;
  turnId: string | null;
  playbackTurnId: string | null;
  playbackOrigin: ModelEnginePlaybackOrigin;
  startReason: string;
  queuedDelayMs: number;
  reason: string;
  diagnostics: CompileDiagnostics;
  feedback: MotionFeedback | null;
}

export type ModelEngineCompileFailedEvent =
  | (ModelEngineCompileFailedEventBase & {
    payloadKind: "semantic_intent";
    intent: SemanticMotionIntent;
  })
  | (ModelEngineCompileFailedEventBase & {
    payloadKind: "speech_only";
    request: SpeechOnlyMotionRequest;
  });

export interface MotionRuntimeStateController {
  setState: (
    status: ModelEngineStatus,
    message: string,
    diagnostics?: CompileDiagnostics | null,
  ) => void;
  setLastCompileReason: (reason: string) => void;
  setLastCompileDiagnostics: (diagnostics: CompileDiagnostics | null) => void;
  setLastStartReason: (reason: string) => void;
  pushHistory: (
    role: ModelEngineHistoryRole,
    text: string,
  ) => void;
}

export interface ModelEngineDependencies extends MotionStartDependencies {
  onInteractionMaterialLifecycle?: (
    event: InteractionMaterialLifecycleEvent,
  ) => void;
  startIdlePlan?: (
    plan: MotionPlanPayload,
    actionId?: string,
    source?: string,
    onTerminal?: IdleParameterPlanTerminalCallback,
    playbackClockReader?: DirectParameterPlanClockReader,
  ) => boolean;
  releaseIdlePlan?: (actionId?: string, reason?: string) => void;
  stopPlan: (reason?: string) => void;
  releasePlan: () => boolean;
  startInteractionSway: (input: InteractionSwayInput) => boolean;
  stopInteractionSway: () => void;
  canStartSpeechOnlyMotion: (
    turnId: string | null,
    messageId: string,
  ) => boolean;
  pushHistory?: (
    role: ModelEngineHistoryRole,
    text: string,
  ) => void;
}

export type { InboundPayloadContext };
