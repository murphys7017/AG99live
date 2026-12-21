import type { MotionPlanPayload } from "./protocol.js";

export type AmbientActionSource = "local" | "material_composition";

export interface AmbientMaterialMetadata {
  recipeId: string;
  fragmentIds: readonly string[];
  atomIds: readonly string[];
}

export interface AmbientActionCandidate {
  id: string;
  source: AmbientActionSource;
  parameterPlan: MotionPlanPayload;
  expiresAt: number;
  metadata?: AmbientMaterialMetadata;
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

export type AmbientActionState =
  | {
    kind: "context";
    connection_ready: boolean;
    model_ready: boolean;
    ambient_motion_enabled: boolean;
    audio_playing: boolean;
    speech_input_active: boolean;
    conversation_preparing: boolean;
    conversation_active: boolean;
    manual_preview_active: boolean;
    model_id: string | null;
    profile_id: string | null;
    profile_revision: number | null;
    catalog_source_hash: string | null;
  } | AmbientActionLifecycleState;

export type AmbientActionLifecycleState =
  | {
    kind: "lifecycle";
    action_id: string;
    source: AmbientActionSource;
    phase: "admitted";
    duration_ms: number;
  }
  | {
    kind: "lifecycle";
    action_id: string;
    source: AmbientActionSource;
    phase: "completed";
  }
  | {
    kind: "lifecycle";
    action_id: string;
    source: AmbientActionSource;
    phase: "rejected" | "failed" | "released";
    reason?: string;
  };
