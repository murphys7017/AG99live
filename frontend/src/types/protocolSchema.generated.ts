// Generated from astrbot_plugin_ag99live_adapter/protocol/schema_manifest.json.
export const PROTOCOL_VERSION = "v2" as const;
export const PRE_ACTION_SCHEMA_VERSION = "olv.pre_action.v2" as const;
export const AUDIO_INPUT_SCHEMA_VERSION = "olv.audio_input.v1" as const;
export const AUDIO_CREDIT_SCHEMA_VERSION = "olv.audio_credit.v1" as const;
export const INCREMENTAL_OUTPUT_SCHEMA_VERSION = "olv.incremental_output.v2" as const;
export const SCHEMA_MODEL_INFO_V4 = "live2d_scan.v4" as const;
export const SCHEMA_MOTION_INTENT_V4 = "engine.motion_intent.v4" as const;
export const SCHEMA_MOTION_TUNING_SAMPLE_V2 = "ag99.motion_tuning_sample.v2" as const;
export const SCHEMA_OUTPUT_SEGMENT_V7 = "output.segment.v7" as const;
export const SCHEMA_AUDIO_FEATURES_V1 = "ag99.audio_features.v1" as const;
export const SCHEMA_SPEECH_ONLY_MOTION_V1 = "ag99.speech_only_motion.v1" as const;
export const SCHEMA_BODY_MOTION_TRACK_V1 = "engine.body_motion_track.v1" as const;
export const SCHEMA_AMBIENT_ACTION_V1 = "ag99.ambient_action.v1" as const;
export const SCHEMA_AMBIENT_ACTION_STATE_V1 = "ag99.ambient_action_state.v1" as const;
export const SCHEMA_MOTION_RUNTIME_CONTEXT_V1 = "ag99.motion_runtime_context.v1" as const;
export const SCHEMA_PARAMETER_ACTION_LIBRARY_V2 = "parameter_action_library.v2" as const;
export const SCHEMA_PARAMETER_PLAN_V3 = "engine.parameter_plan.v3" as const;
export const SCHEMA_PERFORMANCE_CURVE_HINT_V1 = "ag99.performance_curve_hint.v1" as const;
export const SCHEMA_SEMANTIC_AXIS_PROFILE_V3 = "ag99.semantic_axis_profile.v3" as const;
export const SCHEMA_SEMANTIC_AXIS_RELATION_GRAPH_V1 = "ag99.semantic_axis_relation_graph.v1" as const;
export const SCHEMA_VOICE_FOLLOWING_PROFILE_V3 = "ag99.voice_following_profile.v3" as const;

export const PROTOCOL_SCHEMAS = {
  pre_action: PRE_ACTION_SCHEMA_VERSION,
  audio_input: AUDIO_INPUT_SCHEMA_VERSION,
  audio_credit: AUDIO_CREDIT_SCHEMA_VERSION,
  incremental_output: INCREMENTAL_OUTPUT_SCHEMA_VERSION,
  model_info: SCHEMA_MODEL_INFO_V4,
  motion_intent: SCHEMA_MOTION_INTENT_V4,
  motion_tuning_sample: SCHEMA_MOTION_TUNING_SAMPLE_V2,
  output_segment: SCHEMA_OUTPUT_SEGMENT_V7,
  audio_features: SCHEMA_AUDIO_FEATURES_V1,
  speech_only_motion: SCHEMA_SPEECH_ONLY_MOTION_V1,
  body_motion_track: SCHEMA_BODY_MOTION_TRACK_V1,
  ambient_action: SCHEMA_AMBIENT_ACTION_V1,
  ambient_action_state: SCHEMA_AMBIENT_ACTION_STATE_V1,
  motion_runtime_context: SCHEMA_MOTION_RUNTIME_CONTEXT_V1,
  parameter_action_library: SCHEMA_PARAMETER_ACTION_LIBRARY_V2,
  parameter_plan: SCHEMA_PARAMETER_PLAN_V3,
  performance_curve_hint: SCHEMA_PERFORMANCE_CURVE_HINT_V1,
  semantic_axis_profile: SCHEMA_SEMANTIC_AXIS_PROFILE_V3,
  semantic_axis_relation_graph: SCHEMA_SEMANTIC_AXIS_RELATION_GRAPH_V1,
  voice_following_profile: SCHEMA_VOICE_FOLLOWING_PROFILE_V3,
} as const;

export const PROTOCOL_SCHEMA_MANIFEST = {
  protocol_version: PROTOCOL_VERSION,
  schemas: PROTOCOL_SCHEMAS,
} as const;
