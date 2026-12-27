import type { SemanticAxisProfile } from "./semantic-axis-profile";

export const MOTION_MATERIAL_CATALOG_SCHEMA_VERSION = "motion_material_catalog.v1" as const;

export {
  PROTOCOL_SCHEMA_MANIFEST,
  PROTOCOL_SCHEMAS,
  SCHEMA_MODEL_INFO_V4,
  SCHEMA_MOTION_INTENT_V4,
  SCHEMA_MOTION_TUNING_SAMPLE_V2,
  SCHEMA_OUTPUT_SEGMENT_V8,
  SCHEMA_AUDIO_FEATURES_V1,
  SCHEMA_SPEECH_ONLY_MOTION_V1,
  SCHEMA_BODY_MOTION_TRACK_V1,
  SCHEMA_MOTION_RUNTIME_CONTEXT_V1,
  SCHEMA_PARAMETER_ACTION_LIBRARY_V2,
  SCHEMA_PARAMETER_PLAN_V3,
  SCHEMA_PERFORMANCE_CURVE_HINT_V1,
  SCHEMA_SEMANTIC_AXIS_PROFILE_V3,
  SCHEMA_SEMANTIC_AXIS_RELATION_GRAPH_V1,
  SCHEMA_VOICE_FOLLOWING_PROFILE_V3,
} from "./protocolSchema.generated.js";
import {
  PROTOCOL_SCHEMA_MANIFEST,
  PROTOCOL_VERSION,
  SCHEMA_MODEL_INFO_V4,
  SCHEMA_MOTION_INTENT_V4,
  SCHEMA_MOTION_TUNING_SAMPLE_V2,
  SCHEMA_OUTPUT_SEGMENT_V8,
  SCHEMA_AUDIO_FEATURES_V1,
  SCHEMA_SPEECH_ONLY_MOTION_V1,
  SCHEMA_BODY_MOTION_TRACK_V1,
  SCHEMA_MOTION_RUNTIME_CONTEXT_V1,
  SCHEMA_PARAMETER_ACTION_LIBRARY_V2,
  SCHEMA_PARAMETER_PLAN_V3,
  SCHEMA_PERFORMANCE_CURVE_HINT_V1,
  SCHEMA_SEMANTIC_AXIS_PROFILE_V3,
  SCHEMA_SEMANTIC_AXIS_RELATION_GRAPH_V1,
  SCHEMA_VOICE_FOLLOWING_PROFILE_V3,
} from "./protocolSchema.generated.js";

export interface ProtocolEnvelope<TPayload = unknown> {
  type: string;
  version: typeof PROTOCOL_VERSION;
  message_id: string;
  timestamp: string;
  turn_id: string | null;
  source: string;
  payload: TPayload;
}

export interface SpeechOnlyMotionIdentityPayload {
  schema_version: typeof SCHEMA_SPEECH_ONLY_MOTION_V1;
  request_id: string;
  core_turn_id: string;
  persona_result_id: string;
  segment_index: number;
  stream_id: string;
  model_id: string;
  profile_id: string;
  profile_revision: number;
}

export type SystemSpeechOnlyMotionResultPayload =
  | SpeechOnlyMotionIdentityPayload & {
      state: "present";
      plan: MotionPlanPayload;
    }
  | SpeechOnlyMotionIdentityPayload & {
      state: "failed";
      reason: string;
    };

export interface SystemServerInfoPayload {
  ws_url: string;
  http_base_url: string;
  auto_start_mic: boolean;
  product_version: string;
  schema_manifest: ProtocolSchemaManifest;
}

export interface SystemMotionRuntimeContextPayload {
  schema_version: typeof SCHEMA_MOTION_RUNTIME_CONTEXT_V1;
  revision: number;
  model_id: string;
  profile_id: string;
  profile_revision: number;
  last_plan_axes: Record<string, "negative" | "positive">;
}

export type ProtocolSchemaManifest = typeof PROTOCOL_SCHEMA_MANIFEST;

export type OutputSegmentTextSlot =
  | { state: "present"; content: string }
  | { state: "absent" }
  | { state: "failed"; reason: string };

export type OutputSegmentAudioSlot =
  | { state: "present"; url: string }
  | { state: "absent" }
  | { state: "failed"; reason: string };

export type OutputSegmentMotionResourceIntentPayload = Omit<
  Extract<SemanticMotionIntent, { motion_resource_id: string }>,
  | "expression_intensity"
  | "intent_tags"
  | "performance_curve_hint"
  | "summary"
> & {
  expression_intensity?: {
    level: 0 | 1 | 2 | 3;
    peak_score: number;
    primary_travel_percent: number;
    secondary_travel_percent: number;
  };
  intent_tags: string[];
  performance_curve_hint?: never;
  summary?: NonNullable<SemanticMotionIntent["summary"]>;
};

export type OutputSegmentMotionSlot =
  | { state: "pending" }
  | {
    state: "present";
    message_type: "engine.parameter_plan";
    mode: "expressive" | "idle";
    source: string;
    payload: MotionPlanPayload;
  }
  | {
    state: "present";
    message_type: "engine.motion_intent";
    mode: "expressive" | "idle";
    source: string;
    payload: OutputSegmentMotionResourceIntentPayload;
  }
  | { state: "absent" }
  | { state: "failed"; reason: string };

export const SPEECH_CUE_KINDS = [
  "breath",
  "sigh",
  "laugh",
  "chuckle",
  "hesitate",
  "emphasis",
] as const;

export const SPEECH_CUE_POSITIONS = ["before", "after"] as const;

export type OutputSegmentSpeechCue = {
  kind: typeof SPEECH_CUE_KINDS[number];
  phrase_index: number;
  position: typeof SPEECH_CUE_POSITIONS[number];
};

export type OutputSegmentSpeechSlot =
  | { state: "present"; cues: OutputSegmentSpeechCue[] }
  | { state: "absent" };

export type OutputSegmentArdyBodySlot =
  | { state: "present"; track: unknown }
  | { state: "absent" }
  | { state: "failed"; reason: string };

export interface OutputSegmentPayload {
  schema_version: typeof SCHEMA_OUTPUT_SEGMENT_V8;
  sequence: number;
  text: OutputSegmentTextSlot;
  audio: OutputSegmentAudioSlot;
  motion: OutputSegmentMotionSlot;
  speech: OutputSegmentSpeechSlot;
  ardy_body?: OutputSegmentArdyBodySlot;
  images: string[];
  speaker_name: string;
  avatar: string;
}

export interface OutputAudioFeatureFrame {
  frame_index: number;
  t_ms: number;
  voiced: boolean;
  speech_energy: number;
  speech_emphasis: number;
  lip_sync_intensity: number;
  mouth_round: number;
  mouth_wide: number;
  speech_head_gain: number;
  speech_body_gain: number;
  posture_phase: number;
  posture_strength: number;
}

export interface OutputAudioFeaturesPayload {
  schema_version: typeof SCHEMA_AUDIO_FEATURES_V1;
  sequence: number;
  stream_id: string;
  feature_seq: number;
  frame_hop_ms: number;
  status: "ready" | "unavailable" | "failed";
  final: boolean;
  frames: OutputAudioFeatureFrame[];
  reason: string;
}

export interface OutputTranscriptionPayload {
  text: string;
  stage?: "streaming" | "final" | "review";
}

export interface OutputExecutionPayload {
  schema_version: "ag99.execution.v1";
  execution_id: string;
  phase: "requested" | "started" | "output" | "completed" | "failed" | "cancelled" | "approval_required";
  name: string;
  arguments: Record<string, unknown>;
  output: string;
  error: Record<string, unknown> | null;
  reason: string;
  metadata: Record<string, unknown>;
}

export interface ControlTurnFinishedPayload {
  success: boolean;
  reason?: string;
}

export interface ControlSynthFinishedPayload {
  success: boolean;
  reason?: string;
}

export interface ControlErrorPayload {
  message: string;
}

export interface SystemMotionLabRawEventRecordedPayload {
  event_id: string;
}

export type DesktopSettingsAction = "list" | "set";

/** Desktop-owned runtime choices sent on connection and whenever they change. */
export interface SystemDesktopRuntimeSettingsPayload {
  desktop_presence_schema?: "ag99live.desktop_presence.v1";
  desktop_observation_schema?: "ag99live.desktop_observation.v2";
  audio_credit_schema: "olv.audio_credit.v1";
  persona_segment_stream_enabled: boolean;
}

/**
 * Adapter asks the desktop for a machine-local setting. `list` fetches the
 * current value together with the options this desktop actually offers;
 * `set` applies the value the control page chose.
 */
export interface SystemDesktopSettingsQueryPayload {
  request_id: string;
  key: string;
  action: DesktopSettingsAction;
  value?: string;
}

export interface SystemDesktopSettingOption {
  id: string;
  label: string;
}

export interface SystemDesktopSettingsResultPayload {
  request_id: string;
  key: string;
  ok: boolean;
  value?: string;
  options?: SystemDesktopSettingOption[];
  minimum?: number;
  maximum?: number;
  step?: number;
  error?: string;
}

export interface SystemDesktopSettingsSyncCompletePayload {}

export interface StandardChannelInfo {
  label: string;
  available: boolean;
  primary_parameter_id: string;
  primary_parameter_name: string;
  group_name: string;
  candidate_parameter_ids: string[];
}

export interface ParameterEntry {
  id: string;
  name: string;
  group_id: string;
  group_name: string;
  kind: string;
  domain: string;
  channels: string[];
  expression_usage_count: number;
  expression_categories: string[];
  expression_max_abs_value: number;
  expression_mean_abs_value: number;
  expression_blends: string[];
  expression_examples: string[];
  expression_profile: string;
}

export interface ParameterScanPayload {
  source: string;
  total_parameters: number;
  drivable_parameters: number;
  physics_parameters: number;
  expression_parameters: number;
  groups: Array<{
    name: string;
    count: number;
    dominant_domain: string;
    domain_counts: Array<{ name: string; count: number }>;
  }>;
  domain_counts: Array<{ name: string; count: number }>;
  standard_channels: Record<string, StandardChannelInfo>;
  primary_parameters: Array<{
    channel: string;
    parameter_id: string;
    parameter_name: string;
    group_name: string;
  }>;
  parameters: ParameterEntry[];
}

export interface VoiceFollowingChannelProfile {
  channel: string;
  semantic_axis_id: string;
  layer: "head" | "body" | string;
  amplitude_ratio: number;
  follow_delay_ms: number;
}

export interface VoiceFollowingProfile {
  schema_version: typeof SCHEMA_VOICE_FOLLOWING_PROFILE_V3;
  model_id: string;
  revision: number;
  channels: Record<string, VoiceFollowingChannelProfile>;
  summary?: {
    channel_count?: number;
    available_channels?: string[];
  };
}

export interface ExpressionConstraint {
  name: string;
  file: string;
  catalog_id: string;
  catalog_expose_as_resource: boolean;
  parameter_ids: string[];
}

export interface MotionConstraint {
  name: string;
  file: string;
  catalog_id: string;
  catalog_expose_as_resource: boolean;
  group: string;
  group_index: number;
  duration: number;
  parameter_ids: string[];
  catalog_label: string;
  catalog_intensity: string;
}

export interface ParameterActionCounterEntry {
  name: string;
  count: number;
}

export interface ParameterActionAnalysis {
  status: string;
  mode: string;
  error?: string;
}

export interface ParameterActionParameterEntry {
  kind: string;
  channels: string[];
  selected_atom_count: number;
}

export interface ParameterActionAtom {
  id: string;
  name: string;
  label: string;
  parameter_id: string;
  parameter_name: string;
  kind: string;
  domain: string;
  channels: string[];
  primary_channel: string;
  polarity: string;
  semantic_polarity: string;
  trait: string;
  strength: string;
  score: number;
  source_motion: string;
  source_file: string;
  source_group: string;
  source_category: string;
  source_tags: string[];
  duration: number;
  fps: number;
  loop: boolean;
  energy_score: number;
  intensity: string;
}

export interface ParameterActionLibrary {
  schema_version: typeof SCHEMA_PARAMETER_ACTION_LIBRARY_V2;
  extraction_mode: string;
  analysis: ParameterActionAnalysis;
  summary: {
    motion_count: number;
    driver_component_count: number;
    selected_atom_count: number;
    selected_parameter_count: number;
  };
  domains: ParameterActionCounterEntry[];
  channels: ParameterActionCounterEntry[];
  parameters: ParameterActionParameterEntry[];
  atoms: ParameterActionAtom[];
}

export interface MotionMaterialCounterEntry {
  name: string;
  count: number;
}

export interface MotionMaterialActiveWindow {
  start_ratio: number;
  end_ratio: number;
}

export interface MotionMaterialFragment {
  id: string;
  source_motion: string;
  source_file: string;
  duration_ms: number;
  channels: string[];
  domains: string[];
  parameter_ids: string[];
  axis_ids: string[];
  component_ids: string[];
  intensity: string;
  trait: string;
  tags: string[];
  recommended_scenarios: string[];
  compatibility_groups: string[];
  status: string;
  status_reasons: string[];
}

export interface MotionMaterialAtom {
  id: string;
  parameter_id: string;
  axis_ids: string[];
  primary_channel: string;
  polarity: string;
  semantic_polarity: string;
  trait: string;
  strength: string;
  score: number;
  duration_ms: number;
  active_window: MotionMaterialActiveWindow;
  source_fragment_id: string;
  compatibility_groups: string[];
  status: string;
  status_reasons: string[];
}

export interface MotionMaterialCatalog {
  schema_version: typeof MOTION_MATERIAL_CATALOG_SCHEMA_VERSION;
  model_id: string;
  profile_id: string;
  profile_revision: number;
  source_hash: string;
  summary: {
    fragment_count: number;
    atom_count: number;
    ambient_fragment_count: number;
    ambient_atom_count: number;
    compatible_fragment_count: number;
    compatible_atom_count: number;
    status_counts: MotionMaterialCounterEntry[];
    reason_counts: MotionMaterialCounterEntry[];
  };
  fragments: MotionMaterialFragment[];
  atoms: MotionMaterialAtom[];
  diagnostics: {
    profile_ready: boolean;
    status_counts: MotionMaterialCounterEntry[];
    reason_counts: MotionMaterialCounterEntry[];
  };
}

export interface PerformanceCurveHint {
  schema_version: typeof SCHEMA_PERFORMANCE_CURVE_HINT_V1;
  curve_family:
    | "default"
    | "quick_in_hold_soft_out"
    | "slow_in_hold_quick_out"
    | "pulse_then_settle"
    | "soft_breathe";
  entry: "instant" | "quick" | "soft" | "slow";
  hold: "short" | "steady" | "long" | "breathing";
  exit: "quick" | "soft" | "slow";
  emphasis: "none" | "early" | "middle" | "late" | "punctuated";
  energy: "low" | "medium" | "high" | "teasing" | "calm";
}

/** Continuous semantic axis values expressed in the axis unit space. */
export type MotionAxisValueMap = Record<string, number>;
export type MotionAxisValueStep = {
  axis_values: MotionAxisValueMap;
  ms: number;
};

interface NormalizedSemanticMotionIntentBase {
  profile_id: string;
  profile_revision: number;
  model_id: string;
  mode: "expressive" | "idle";
  intent_tags?: string[];
  emotion_label: string;
  performance_curve_hint?: PerformanceCurveHint;
  summary?: {
    axis_count?: number;
    active_groups?: string[];
    skeleton_groups?: string[];
    skeleton_groups_present?: string[];
    missing_skeleton_groups?: string[];
    max_delta_from_neutral?: number;
    neutralish_axis_count?: number;
    expressive_axis_count?: number;
    neutralish_axes?: string[];
    expressive_axes?: string[];
    outside_soft_range_axes?: string[];
    pose_descriptors?: string[];
  };
}

interface NormalizedSemanticMotionIntentV4Base
  extends NormalizedSemanticMotionIntentBase {
  schema_version: typeof SCHEMA_MOTION_INTENT_V4;
  axes?: never;
  resource_id?: never;
}

export type NormalizedSemanticMotionIntentV4 =
  NormalizedSemanticMotionIntentV4Base & (
    | {
      axis_levels?: never;
      axis_values?: never;
      motion_steps: MotionAxisValueStep[];
      motion_resource_id?: never;
      expression_resource_id?: string;
    }
    | {
      axis_levels?: never;
      axis_values?: never;
      motion_steps?: never;
      expression_resource_id?: never;
      motion_resource_id: string;
    }
  );

/** Normalized semantic motion intent consumed by ModelEngine. */
export type NormalizedSemanticMotionIntent = NormalizedSemanticMotionIntentV4;

/** Raw pose DTO used only by the Web Motion Lab preview editor. */
export interface MotionPreviewIntent {
  schema_version: typeof SCHEMA_MOTION_INTENT_V4;
  model_id: string;
  profile_id: string;
  profile_revision: number;
  mode: "expressive" | "idle";
  emotion_label: string;
  intent_tags: string[];
  duration_ms: number;
  axis_values: MotionAxisValueMap;
}

export interface DirectParameterPlanTiming {
  duration_ms: number;
  blend_in_ms: number;
  hold_ms: number;
  blend_out_ms: number;
  curve_preset?: PerformanceCurvePresetName;
}

export type PerformanceCurvePresetName =
  | "smooth_hold"
  | "snap_hold_soft_release"
  | "slow_build_quick_release"
  | "pulse_settle"
  | "breathing_swell";

export type ParameterResponsePolicy =
  | { kind: "bounded" }
  | {
      kind: "spring";
      frequency_hz: number;
      damping_ratio: number;
    };

export interface SemanticParameterPlanEntry {
  axis_id: string;
  parameter_id: string;
  activation_at_ms: number;
  target_value: number;
  neutral_target_value: number;
  weight: number;
  input_value?: number;
  source: SemanticParameterPlanSource;
  keyframes?: Array<{
    at_ms: number;
    transition_ms: number;
    target_value: number;
    input_value?: number;
  }>;
  modulation?: {
    kind: "speech_gesture_track";
    preset: "calm_explain" | "lively_chat" | "gentle_support" | "emphatic";
    amplitude: number;
    direction: 1 | -1;
    delay_ms: number;
    points: Array<{
      at_ms: number;
      transition_ms: number;
      value: number;
    }>;
  };
  dynamics: {
    max_velocity: number;
    max_acceleration: number;
    max_speech_offset: number;
    response: ParameterResponsePolicy;
  };
}

export const SEMANTIC_PARAMETER_PLAN_SOURCES = [
  "semantic_axis",
  "relation_graph",
  "speech_pose",
  "expression",
  "continuity",
  "manual",
] as const;

export type SemanticParameterPlanSource =
  typeof SEMANTIC_PARAMETER_PLAN_SOURCES[number];

export function isSemanticParameterPlanSource(
  value: unknown,
): value is SemanticParameterPlanSource {
  return typeof value === "string"
    && (SEMANTIC_PARAMETER_PLAN_SOURCES as readonly string[]).includes(value);
}

export interface SemanticParameterPlan {
  schema_version: typeof SCHEMA_PARAMETER_PLAN_V3;
  profile_id: string;
  profile_revision: number;
  model_id: string;
  mode: "expressive" | "idle";
  emotion_label: string;
  resource?: SemanticPlanResource;
  timing: DirectParameterPlanTiming;
  parameters: SemanticParameterPlanEntry[];
  diagnostics?: {
    warnings?: string[];
  };
  summary?: {
    axis_count?: number;
    parameter_count?: number;
    target_duration_ms?: number;
    active_groups?: string[];
    skeleton_groups?: string[];
    skeleton_groups_present?: string[];
    missing_skeleton_groups?: string[];
    max_delta_from_neutral?: number;
    neutralish_axis_count?: number;
    expressive_axis_count?: number;
    neutralish_axes?: string[];
    expressive_axes?: string[];
    outside_soft_range_axes?: string[];
    pose_descriptors?: string[];
  };
}

export interface SemanticExpressionPlanResource {
  kind: "expression";
  resource_id: string;
  expression_id: string;
  parameter_ids: string[];
}

export type SemanticPlanResource = SemanticExpressionPlanResource;

export type SemanticMotionIntent = NormalizedSemanticMotionIntent;
export type MotionPlanPayload = SemanticParameterPlan;

export interface MotionResourcePayload {
  model_id: string;
  motion_id: string;
  group: string;
  index: number;
  file: string;
  label: string;
  emotion_label: string;
  duration_ms: number | null;
  priority: number;
  summary?: {
    source?: string;
  };
}

export interface ModelSummary {
  name: string;
  root_path: string;
  model_path: string;
  model_url: string;
  icon_url: string;
  parameter_scan: ParameterScanPayload;
  parameter_action_library: ParameterActionLibrary;
  motion_material_catalog?: MotionMaterialCatalog | null;
  constraints: {
    expressions: ExpressionConstraint[];
    motions: MotionConstraint[];
  };
  semantic_axis_profile?: SemanticAxisProfile | null;
  voice_following_profile?: VoiceFollowingProfile | null;
}

export interface RuntimeCacheErrorsPayload {
  root?: string;
  scan_cache?: string;
  motion_tuning_samples?: string;
}

export interface ModelSyncInfo {
  schema_version: typeof SCHEMA_MODEL_INFO_V4;
  selected_model: string;
  available_models: string[];
  models: ModelSummary[];
}

export interface SystemModelSyncPayload {
  model_info: ModelSyncInfo;
  runtime_cache_errors: RuntimeCacheErrorsPayload;
}

export interface MotionTuningSampleProtocolPayload {
  schema_version: typeof SCHEMA_MOTION_TUNING_SAMPLE_V2;
  id: string;
  created_at: string;
  source_record_id: string;
  turn_id: string;
  message_id: string;
  model_name: string;
  profile_id: string;
  profile_revision: number;
  profile_hash?: string;
  transform_version?: string;
  emotion_label: string;
  user_text: string;
  assistant_text: string;
  feedback: string;
  tags: string[];
  enabled_for_llm_reference?: boolean;
  original_axes: Record<string, number>;
  raw_axis_values?: Record<string, number>;
  resolved_axes?: Record<string, number>;
  constrained_axes?: Record<string, number>;
  adjusted_axes?: Record<string, number>;
  compiled_semantic_motion: unknown;
}

export interface SystemMotionTuningSampleSavePayload {
  sample: MotionTuningSampleProtocolPayload;
}

export interface SystemMotionTuningSampleDeletePayload {
  sample_id: string;
}

export interface SystemMotionTuningSamplesStatePayload {
  root_error?: string;
  samples: MotionTuningSampleProtocolPayload[];
  load_error?: string;
  diagnostics?: string[];
  effective_examples?: Array<{
    category?: string;
    input: string;
    output: {
      intent_tags: string[];
      motion_steps?: Array<{
        axis_values: Record<string, number>;
        ms: number;
      }>;
      expression_resource_id?: string;
      motion_resource_id?: string;
    };
    source?: string;
    tags?: string[];
  }>;
}

export interface SystemDesktopObservationRequestPayload {
  schema_version: "ag99live.desktop_observation.v2";
  request_id: string;
}

export type SystemDesktopMediaStatePayload =
  import("./desktopMedia.js").DesktopMediaState;
