import { reactive, ref, watch, type Ref } from "vue";
import { cloneJson } from "../utils/cloneJson.js";
import { roundTo } from "../utils/number.js";
import {
  SCHEMA_MOTION_INTENT_V4,
  SCHEMA_MOTION_TUNING_SAMPLE_V2,
} from "../types/protocol.js";
import type {
  SemanticMotionIntent,
  SemanticParameterPlan,
} from "../types/protocol.js";
import type {
  CompiledSemanticMotion,
} from "../types/compiledSemanticMotion.js";
import type {
  DesktopMotionTuningSample,
} from "../types/desktop.js";
import type {
  SemanticAxisDefinition,
  SemanticAxisProfile,
} from "../types/semantic-axis-profile.js";
import type {
  MotionDraftSource,
  MotionTuningSampleSnapshot,
} from "./motionTuningTypes.js";

interface MotionTuningDraftCallbacks {
  previewSemanticMotionIntent: (intent: SemanticMotionIntent) => void;
  previewRecordedParameterPlan: (
    plan: SemanticParameterPlan,
    semanticMotion: CompiledSemanticMotion,
    assistantText: string,
  ) => void;
  saveMotionTuningSample: (sample: DesktopMotionTuningSample) => void;
  deleteMotionTuningSample: (sampleId: string) => void;
}

interface MotionTuningDraftInputs {
  currentProfile: Readonly<Ref<SemanticAxisProfile | null>>;
  promptAxes: Readonly<Ref<readonly SemanticAxisDefinition[]>>;
  selectedDraftSource: Readonly<Ref<MotionDraftSource | null>>;
  callbacks: MotionTuningDraftCallbacks;
}

export function useMotionTuningDraft(inputs: MotionTuningDraftInputs) {
  const emotionLabelText = ref("");
  const feedbackText = ref("");
  const tagsText = ref("");
  const enabledForLlmReference = ref(true);
  const draftAxes = reactive<Record<string, number>>({});
  const explicitDraftAxisIds = reactive(new Set<string>());
  const playStatusText = ref("");
  const saveStatusText = ref("");

  watch(
    inputs.selectedDraftSource,
    (source) => {
      resetDraftAxes(source);
      emotionLabelText.value = source?.emotionLabel ?? "";
      feedbackText.value = source?.sample?.feedback ?? "";
      tagsText.value = source ? getDraftTags(source).join(", ") : "";
      enabledForLlmReference.value = source?.sample
        ? Boolean(source.sample.enabledForLlmReference)
        : true;
      playStatusText.value = "";
      saveStatusText.value = "";
    },
    { immediate: true },
  );

  watch(
    () => {
      const profile = inputs.currentProfile.value;
      if (!profile) {
        return "";
      }
      return `${profile.model_id}:${profile.revision}`;
    },
    () => {
      resetDraftAxes(inputs.selectedDraftSource.value);
      playStatusText.value = "";
      saveStatusText.value = "";
    },
  );

  function resetDraftAxes(source: MotionDraftSource | null): void {
    for (const key of Object.keys(draftAxes)) {
      delete draftAxes[key];
    }
    explicitDraftAxisIds.clear();
    if (!source || source.motionKind === "sequence") {
      return;
    }

    const sourceExplicitAxisIds = new Set(source.explicitAxisIds);
    for (const axis of inputs.promptAxes.value) {
      const sourceValue = source.axes[axis.id];
      const value = sourceValue ?? axis.neutral;
      draftAxes[axis.id] = value;
      if (sourceExplicitAxisIds.has(axis.id)) {
        explicitDraftAxisIds.add(axis.id);
      }
    }
  }

  function updateAxisValue(axis: SemanticAxisDefinition, event: Event): void {
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) {
      return;
    }
    const value = Number(target.value);
    if (!Number.isFinite(value)) {
      return;
    }
    draftAxes[axis.id] = clamp(value, axis.value_range[0], axis.value_range[1]);
    explicitDraftAxisIds.add(axis.id);
  }

  function playAdjustedIntent(): void {
    if (inputs.selectedDraftSource.value?.error) {
      playStatusText.value = `当前记录不可编辑：${inputs.selectedDraftSource.value.error}`;
      return;
    }
    const intent = buildAdjustedPoseIntent();
    if (!intent) {
      playStatusText.value = "请至少调整一个主轴并填写标签后再预览。";
      return;
    }

    inputs.callbacks.previewSemanticMotionIntent(intent);
    playStatusText.value = "";
  }

  function buildAdjustedPoseIntent(): SemanticMotionIntent | null {
    const profile = inputs.currentProfile.value;
    const source = inputs.selectedDraftSource.value;
    if (!profile || !source || source.error || source.motionKind !== "pose") {
      return null;
    }
    const intentTags = parseTags(tagsText.value);
    if (!intentTags.length) {
      return null;
    }
    const axisValues: Record<string, number> = {};
    for (const axis of inputs.promptAxes.value) {
      if (!explicitDraftAxisIds.has(axis.id)) {
        continue;
      }
      const value = Number(draftAxes[axis.id] ?? axis.neutral);
      if (!Number.isFinite(value)) {
        continue;
      }
      const clampedValue = clamp(value, axis.value_range[0], axis.value_range[1]);
      axisValues[axis.id] = roundTo(clampedValue, 4);
    }
    if (!Object.keys(axisValues).length) {
      return null;
    }
    return {
      schema_version: SCHEMA_MOTION_INTENT_V4,
      model_id: profile.model_id,
      profile_id: profile.profile_id,
      profile_revision: profile.revision,
      mode: source.mode,
      emotion_label: normalizeEmotionLabel(emotionLabelText.value, source.emotionLabel),
      intent_tags: intentTags,
      duration_hint_ms: Math.round(source.durationMs),
      axis_values: axisValues,
    };
  }

  function buildAdjustedSampleSemanticMotion(): CompiledSemanticMotion | null {
    const profile = inputs.currentProfile.value;
    const source = inputs.selectedDraftSource.value;
    if (!profile || !source || source.error) {
      return null;
    }
    const recorded = source.record?.semanticMotion ?? source.sample?.compiledSemanticMotion;
    if (!recorded) {
      return null;
    }
    const intentTags = parseTags(tagsText.value);
    if (!intentTags.length) {
      return null;
    }
    const emotionLabel = normalizeEmotionLabel(emotionLabelText.value, source.emotionLabel);
    if (source.motionKind === "sequence") {
      if (recorded.kind !== "sequence") {
        return null;
      }
      return {
        ...cloneJson(recorded),
        emotionLabel,
        intentTags,
      };
    }

    if (recorded.kind !== "pose") {
      return null;
    }
    const axes: Record<string, number> = {};
    for (const axis of inputs.promptAxes.value) {
      if (!explicitDraftAxisIds.has(axis.id)) {
        continue;
      }
      const value = Number(draftAxes[axis.id] ?? axis.neutral);
      if (Number.isFinite(value)) {
        axes[axis.id] = clamp(value, axis.value_range[0], axis.value_range[1]);
      }
    }
    if (!Object.keys(axes).length) {
      return null;
    }
    return {
      ...cloneJson(recorded),
      kind: "pose",
      emotionLabel,
      intentTags,
      axes: Object.entries(axes).map(([axisId, value]) => ({
        axisId,
        value,
        neutralValue: profile.axes.find((axis) => axis.id === axisId)?.neutral ?? 0,
        source: "semantic_axis" as const,
      })),
    };
  }

  function playRecordedPlan(): void {
    const record = inputs.selectedDraftSource.value?.record;
    if (!record?.semanticMotion || !record.plan) {
      playStatusText.value = "当前没有可重放的历史动作计划。";
      return;
    }

    inputs.callbacks.previewRecordedParameterPlan(
      cloneJson(record.plan),
      cloneJson(record.semanticMotion),
      record.assistantText,
    );
    playStatusText.value = "";
  }

  function saveSample(): void {
    const source = inputs.selectedDraftSource.value;
    const profile = inputs.currentProfile.value;
    if (!source || !profile) {
      saveStatusText.value = "当前没有可保存的动作参考或主轴 profile。";
      return;
    }
    if (source.error) {
      saveStatusText.value = `当前记录不可保存：${source.error}`;
      return;
    }

    const compiledSemanticMotion = buildAdjustedSampleSemanticMotion();
    if (!compiledSemanticMotion) {
      saveStatusText.value = "当前第一阶段动作结果无效，无法保存。";
      return;
    }
    if (!source.turnId || !source.messageId || !source.sourceRecordId) {
      saveStatusText.value = "当前记录缺少完整 turn/message 身份，无法安全保存为参考样本。";
      return;
    }
    const now = new Date();
    const emotionLabel = normalizeEmotionLabel(emotionLabelText.value, source.emotionLabel);
    const sample: DesktopMotionTuningSample = {
      schemaVersion: SCHEMA_MOTION_TUNING_SAMPLE_V2,
      id: `motion-sample-${now.getTime()}-${Math.random().toString(36).slice(2, 8)}`,
      createdAt: now.toISOString(),
      sourceRecordId: source.sourceRecordId,
      turnId: source.turnId,
      messageId: source.messageId,
      modelName: profile.model_id,
      profileId: profile.profile_id,
      profileRevision: profile.revision,
      profileHash: source.record?.diagnostics?.transformTrace?.profileHash ?? profile.source_hash,
      transformVersion: source.record?.diagnostics?.transformTrace?.transformVersion ?? "",
      emotionLabel,
      userText: source.sample?.userText ?? "",
      assistantText: source.sample?.assistantText ?? source.assistantText,
      feedback: source.motionKind === "pose" ? feedbackText.value.trim() : source.sample?.feedback ?? "",
      tags: parseTags(tagsText.value),
      enabledForLlmReference: enabledForLlmReference.value,
      originalAxes: source.motionKind === "pose" ? { ...source.axes } : {},
      rawAxisValues: {
        ...(source.record?.diagnostics?.transformTrace?.rawAxisValues
          ?? source.sample?.rawAxisValues
          ?? {}),
      },
      resolvedAxes: {
        ...(source.record?.diagnostics?.transformTrace?.resolvedAxes ?? source.axes),
      },
      constrainedAxes: {
        ...(source.record?.diagnostics?.transformTrace?.constrainedAxes ?? source.axes),
      },
      adjustedAxes: source.motionKind === "pose" ? normalizeDraftAxes(profile) : undefined,
      compiledSemanticMotion,
    };

    inputs.callbacks.saveMotionTuningSample(sample);
    saveStatusText.value = sample.enabledForLlmReference
      ? "样本保存请求已提交到后端，保存后会进入后端 few-shot 参考池。"
      : "样本保存请求已提交到后端，但暂不作为大模型参考例子。";
  }

  function toggleSampleReference(sample: MotionTuningSampleSnapshot, enabled: boolean): void {
    const mutableSample = cloneJson(sample) as DesktopMotionTuningSample;
    inputs.callbacks.saveMotionTuningSample({
      ...mutableSample,
      tags: [...mutableSample.tags],
      originalAxes: { ...mutableSample.originalAxes },
      rawAxisValues: { ...(mutableSample.rawAxisValues ?? {}) },
      resolvedAxes: { ...(mutableSample.resolvedAxes ?? {}) },
      constrainedAxes: { ...(mutableSample.constrainedAxes ?? {}) },
      adjustedAxes: mutableSample.adjustedAxes
        ? { ...mutableSample.adjustedAxes }
        : undefined,
      compiledSemanticMotion: cloneJson(mutableSample.compiledSemanticMotion),
      enabledForLlmReference: enabled,
    });
  }

  function deleteSample(sampleId: string): void {
    inputs.callbacks.deleteMotionTuningSample(sampleId);
  }

  function normalizeDraftAxes(currentProfile: SemanticAxisProfile): Record<string, number> {
    const result: Record<string, number> = {};
    for (const axis of currentProfile.axes) {
      if (axis.control_role !== "primary" && axis.control_role !== "hint") {
        continue;
      }
      if (!explicitDraftAxisIds.has(axis.id)) {
        continue;
      }
      const value = Number(draftAxes[axis.id] ?? axis.neutral);
      result[axis.id] = roundTo(clamp(value, axis.value_range[0], axis.value_range[1]), 4);
    }
    return result;
  }

  function getDraftTags(source: MotionDraftSource): string[] {
    if (source.sample?.tags.length) {
      return [...source.sample.tags];
    }
    const motion = source.record?.semanticMotion ?? source.sample?.compiledSemanticMotion;
    return motion?.intentTags ? [...motion.intentTags] : [];
  }

  function normalizeEmotionLabel(value: string, fallback: string): string {
    return value.trim().slice(0, 80) || fallback.trim() || "manual_tuning";
  }

  function toggleDraftSourceReference(source: MotionDraftSource, event: Event): void {
    const enabled = (event.target as HTMLInputElement).checked;
    if (source.sample) {
      toggleSampleReference(source.sample, enabled);
    }
  }

  return {
    draftAxes,
    emotionLabelText,
    enabledForLlmReference,
    feedbackText,
    playAdjustedIntent,
    playRecordedPlan,
    playStatusText,
    saveSample,
    saveStatusText,
    tagsText,
    toggleDraftSourceReference,
    updateAxisValue,
    deleteSample,
  };
}

function parseTags(value: string): string[] {
  const seen = new Set<string>();
  const tags: string[] = [];
  for (const item of value.split(/[,，\s]+/)) {
    const tag = item.trim();
    if (!tag || seen.has(tag)) {
      continue;
    }
    seen.add(tag);
    tags.push(tag);
  }
  return tags;
}

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

