import type {
  DesktopMotionPlaybackRecord,
  DesktopMotionTuningSample,
} from "../types/desktop.js";
import type {
  CompiledSemanticMotion,
} from "../types/compiledSemanticMotion.js";
import type {
  SemanticParameterPlan,
} from "../types/protocol.js";

export type MotionTuningSampleSnapshot = Readonly<DesktopMotionTuningSample>;

export type LlmReferenceEntry = Readonly<{
  id: string;
  title: string;
  subtitle: string;
  description: string;
  axes: Record<string, number>;
  tags: readonly string[];
  sourceLabel: string;
  enabled: boolean;
  sample?: DesktopMotionTuningSample;
}>;

export type SemanticMotionPlaybackRecord = DesktopMotionPlaybackRecord & {
  payloadKind: "semantic_intent";
  plan: SemanticParameterPlan;
};

export type MotionDraftSource = Readonly<{
  id: string;
  sourceRecordId: string;
  turnId: string;
  messageId: string;
  mode: "expressive" | "idle";
  emotionLabel: string;
  assistantText: string;
  createdAt: string;
  sourceLabel: string;
  motionKind: "pose" | "sequence";
  axes: Record<string, number>;
  rawAxisValues?: Record<string, number>;
  explicitAxisIds: readonly string[];
  error?: string;
  durationMs: number;
  record?: SemanticMotionPlaybackRecord;
  sample?: DesktopMotionTuningSample;
}>;

