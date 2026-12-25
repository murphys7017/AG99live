export interface ReactionActionTemplate {
  id: string;
  label: string;
  description: string;
  emotionLabel: string;
  semanticGroups: readonly string[];
  axisIds: readonly string[];
  axisCount: number;
  durationMs: number;
  intensityScale: number;
  triggers: readonly string[];
}

/**
 * Hand-authored semantic action recipes. They resolve against the selected
 * model profile at runtime, so the catalog never stores raw model parameters.
 */
export const REACTION_ACTION_CATALOG: readonly ReactionActionTemplate[] = [
  {
    id: "soft_sway",
    label: "轻柔晃动",
    description: "待机时以清楚可见的左右转头和侧倾舒展往返，结束时平缓回中。",
    emotionLabel: "calm",
    semanticGroups: ["head", "body"],
    axisIds: ["head_yaw", "head_roll", "body_yaw", "body_roll"],
    axisCount: 2,
    durationMs: 4_800,
    intensityScale: 0.52,
    triggers: ["idle", "waiting"],
  },
  {
    id: "small_glance",
    label: "小幅扫视",
    description: "视线带动头部左右扫视，方向清楚，平缓回中。",
    emotionLabel: "attentive",
    semanticGroups: ["gaze", "head"],
    axisIds: ["gaze_x", "head_yaw"],
    axisCount: 2,
    durationMs: 4_200,
    intensityScale: 0.46,
    triggers: ["idle", "attention"],
  },
  {
    id: "gentle_nod",
    label: "轻微点头",
    description: "低幅度点头和身体回应，适合确认或认可。",
    emotionLabel: "agreeable",
    semanticGroups: ["head", "body"],
    axisIds: ["head_pitch", "body_pitch"],
    axisCount: 2,
    durationMs: 1_600,
    intensityScale: 0.48,
    triggers: ["acknowledge"],
  },
  {
    id: "breath_pause",
    label: "呼吸停顿",
    description: "以呼吸轴和身体轻微变化维持自然的等待状态。",
    emotionLabel: "resting",
    semanticGroups: ["breath", "body"],
    axisIds: ["breath", "body_roll"],
    axisCount: 2,
    durationMs: 2_200,
    intensityScale: 0.32,
    triggers: ["rest"],
  },
  {
    id: "relaxed_sway",
    label: "舒缓侧摆",
    description: "待机时缓慢左右侧摆身体，动作幅度清楚可见，再平滑回中。",
    emotionLabel: "resting",
    semanticGroups: ["body"],
    axisIds: ["body_yaw", "body_roll"],
    axisCount: 2,
    durationMs: 5_600,
    intensityScale: 0.46,
    triggers: ["idle", "waiting"],
  },
  {
    id: "curious_tilt",
    label: "好奇歪头",
    description: "先移动视线，再用轻微侧倾表达好奇。",
    emotionLabel: "curious",
    semanticGroups: ["gaze", "head"],
    axisIds: ["gaze_x", "head_yaw", "head_roll"],
    axisCount: 3,
    durationMs: 2_400,
    intensityScale: 0.46,
    triggers: ["attention", "cursor", "desktop"],
  },
  {
    id: "quiet_attention",
    label: "安静注视",
    description: "幅度较小、保持时间较长的注视动作，适合等待和观察。",
    emotionLabel: "attentive",
    semanticGroups: ["gaze", "head"],
    axisIds: ["gaze_x", "head_yaw"],
    axisCount: 2,
    durationMs: 2_700,
    intensityScale: 0.38,
    triggers: ["attention", "cursor", "desktop"],
  },
  {
    id: "soft_acknowledge",
    label: "柔和回应",
    description: "点头、轻晃和呼吸组合成一段短回应。",
    emotionLabel: "acknowledge",
    semanticGroups: ["head", "body", "breath"],
    axisIds: ["head_pitch", "head_yaw", "body_yaw", "breath"],
    axisCount: 3,
    durationMs: 2_000,
    intensityScale: 0.44,
    triggers: ["acknowledge", "conversation_gap"],
  },
  {
    id: "micro_surprise",
    label: "轻微惊讶",
    description: "短促抬头和表情变化，适合桌面变化或突发注意。",
    emotionLabel: "surprised",
    semanticGroups: ["head", "brow", "eye"],
    axisIds: ["head_pitch", "head_yaw", "brow_bias", "eye_open_left", "eye_open_right"],
    axisCount: 3,
    durationMs: 1_500,
    intensityScale: 0.5,
    triggers: ["desktop", "attention"],
  },
  {
    id: "settle_after_notice",
    label: "注意后回稳",
    description: "从注意动作回到中立，适合事件反应结束后的收束。",
    emotionLabel: "settling",
    semanticGroups: ["gaze", "head", "body"],
    axisIds: ["gaze_x", "head_yaw", "head_roll", "body_yaw", "body_roll"],
    axisCount: 3,
    durationMs: 2_300,
    intensityScale: 0.38,
    triggers: ["attention_release", "cursor_release", "desktop_release"],
  },
];

export function getReactionActionTemplate(
  actionId: string,
): ReactionActionTemplate | null {
  const normalized = actionId.trim();
  return REACTION_ACTION_CATALOG.find((template) => template.id === normalized) ?? null;
}
import {
  SCHEMA_MOTION_INTENT_V4,
  type MotionAxisValueStep,
  type NormalizedSemanticMotionIntent,
} from "../../types/protocol.js";
import type { SemanticAxisDefinition, SemanticAxisProfile } from "../../types/semantic-axis-profile.js";


export function buildReactionMotionIntent(
  profile: SemanticAxisProfile,
  template: ReactionActionTemplate,
  sequence = 0,
  allowedAxisIds: readonly string[] = template.axisIds,
): Extract<NormalizedSemanticMotionIntent, { motion_steps: MotionAxisValueStep[] }> | null {
  const axes = profile.axes
    .filter((axis) => axis.control_role === "primary"
      || axis.control_role === "hint" || axis.control_role === "ambient")
    .filter((axis) => axis.parameter_bindings.length > 0)
    .filter((axis) => allowedAxisIds.includes(axis.id) && template.axisIds.includes(axis.id))
    .filter((axis) => template.semanticGroups.includes(axis.semantic_group))
    .sort((left, right) => left.id.localeCompare(right.id));
  const selected: SemanticAxisDefinition[] = [];
  for (let index = 0; index < template.axisCount && axes.length > 0; index += 1) {
    const axis = axes[(sequence + index) % axes.length];
    if (!selected.some((item) => item.id === axis.id)) selected.push(axis);
  }
  const targetValues: Record<string, number> = {};
  const neutralValues: Record<string, number> = {};
  for (const [index, axis] of selected.entries()) {
    const direction = (sequence + index) % 2 === 0 ? 1 : -1;
    const target = buildTargetValue(axis, direction, template.intensityScale);
    if (target === null || target === axis.neutral) continue;
    targetValues[axis.id] = target;
    neutralValues[axis.id] = axis.neutral;
  }
  if (Object.keys(targetValues).length === 0) return null;
  return {
    schema_version: SCHEMA_MOTION_INTENT_V4,
    profile_id: profile.profile_id,
    profile_revision: profile.revision,
    model_id: profile.model_id,
    mode: "idle",
    intent_tags: ["ambient", "local", template.id],
    emotion_label: template.emotionLabel,
    motion_steps: [
      { axis_values: neutralValues, ms: Math.round(template.durationMs * 0.25) },
      { axis_values: targetValues, ms: Math.round(template.durationMs * 0.5) },
      {
        axis_values: neutralValues,
        ms: template.durationMs
          - Math.round(template.durationMs * 0.25)
          - Math.round(template.durationMs * 0.5),
      },
    ],
  };
}

function buildTargetValue(
  axis: SemanticAxisDefinition,
  direction: 1 | -1,
  intensityScale: number,
): number | null {
  const lower = Math.max(axis.value_range[0], axis.strong_range[0]);
  const upper = Math.min(axis.value_range[1], axis.strong_range[1]);
  const room = direction > 0 ? upper - axis.neutral : axis.neutral - lower;
  if (!Number.isFinite(room) || room <= 0) return null;
  const target = axis.neutral + direction * Math.max(1, Math.round(room * intensityScale));
  return Math.min(upper, Math.max(lower, target));
}
