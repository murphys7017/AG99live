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
import type {
  InboundPayloadContext,
  MotionPlaybackClockReader,
} from "../contracts.js";
import type { NormalizedMotionPayload } from "../../types/motion.js";
import type {
  CompileDiagnostics,
  CompiledSemanticMotion,
} from "../../types/compiledSemanticMotion.js";
import type { ModelEngineSettings } from "../settings.js";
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
  payloadKind: NormalizedMotionPayload["kind"]
    | "parameter_plan"
    | "compiled_semantic_motion";
}

export type ModelEnginePlaybackTerminalEvent = DirectParameterPlanTerminalEvent;

export interface MotionFeedback {
  code: string;
  message: string;
  fields: string[];
}

export interface InteractionMaterialLifecycleEvent {
  phase: "started" | "completed" | "stopped" | "failed";
  actionId: string;
  turnId: string;
  messageId: string;
  recipeId: string;
  reason?: string;
  fragmentIds?: readonly string[];
  atomIds?: readonly string[];
  plan: MotionPlanPayload;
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
  payloadKind: NormalizedMotionPayload["kind"]
    | "parameter_plan"
    | "compiled_semantic_motion";
  diagnostics: CompileDiagnostics | null;
  playerMessage: string;
  /** SDK 分配给本次动作计划的唯一 runId，用于完成事件归属校验。 */
  runId: string;
}

export type ModelEnginePlanStartedEvent =
  | (ModelEnginePlanStartedEventBase & {
    payloadKind: "parameter_plan";
    executionKind: "parameter_plan";
    plan: MotionPlanPayload;
    semanticMotion?: null;
    motion?: null;
  })
  | (ModelEnginePlanStartedEventBase & {
    payloadKind: "compiled_semantic_motion";
    executionKind: "parameter_plan";
    semanticMotion: CompiledSemanticMotion;
    plan: MotionPlanPayload;
    motion?: null;
  })
  | (ModelEnginePlanStartedEventBase & {
    payloadKind: "parameter_plan";
    executionKind: "parameter_plan";
    plan: MotionPlanPayload;
    semanticMotion?: null;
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

export type ModelEngineCompileFailedEvent = ModelEngineCompileFailedEventBase & {
  payloadKind: "semantic_intent";
  intent: SemanticMotionIntent;
};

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
  pushHistory?: (
    role: ModelEngineHistoryRole,
    text: string,
  ) => void;
}

export type { InboundPayloadContext };
