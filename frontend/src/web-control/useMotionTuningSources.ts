import { computed, ref, watch, type Ref } from "vue";
import {
  matchesProfileIdentityScope,
  type DesktopMotionPlaybackRecord,
  type DesktopMotionTuningEffectiveExample,
  type DesktopMotionTuningSample,
} from "../types/desktop.js";
import type {
  SemanticAxisDefinition,
  SemanticAxisProfile,
} from "../types/semantic-axis-profile.js";
import { SCHEMA_PARAMETER_PLAN_V3 } from "../types/protocol.js";
import {
  buildMotionDiagnosticLines,
  formatAxisList,
  formatRecordTime,
} from "./motionTuningDiagnostics.js";
import type {
  LlmReferenceEntry,
  MotionDraftSource,
  SemanticMotionPlaybackRecord,
} from "./motionTuningTypes.js";

const RECENT_RECORD_LIMIT = 20;

interface MotionTuningSourceInputs {
  semanticProfile: Readonly<Ref<SemanticAxisProfile | null>>;
  motionPlaybackRecords: Readonly<Ref<readonly DesktopMotionPlaybackRecord[]>>;
  motionTuningSamples: Readonly<Ref<readonly DesktopMotionTuningSample[]>>;
  effectiveExamples: Readonly<Ref<readonly DesktopMotionTuningEffectiveExample[]>>;
}

export function useMotionTuningSources(inputs: MotionTuningSourceInputs) {
  const selectedRecordId = ref("");
  const selectedReferenceId = ref("");
  const activeSourceTab = ref<"history" | "saved">("history");

  const currentProfile = computed(() => inputs.semanticProfile.value);
  const promptAxes = computed<SemanticAxisDefinition[]>(() => {
    const profile = currentProfile.value;
    if (!profile) {
      return [];
    }
    return profile.axes.filter((axis) =>
      axis.control_role === "primary" || axis.control_role === "hint",
    );
  });
  const savedSamples = computed(() =>
    inputs.motionTuningSamples.value.filter((sample) =>
      matchesCurrentProfileSample(sample, currentProfile.value)),
  );
  const recentSemanticRecords = computed(() =>
    inputs.motionPlaybackRecords.value
      .filter(isSemanticMotionPlaybackRecord)
      .slice(0, RECENT_RECORD_LIMIT),
  );
  const historyDraftSources = computed<MotionDraftSource[]>(() =>
    recentSemanticRecords.value.map((record) =>
      buildHistoryDraftSource(record, currentProfile.value)),
  );
  const effectiveExamples = computed(() => inputs.effectiveExamples.value);
  const llmReferenceEntries = computed<LlmReferenceEntry[]>(() => {
    const entries: LlmReferenceEntry[] = [];

    for (const sample of savedSamples.value) {
      entries.push({
        id: `sample:${sample.id}`,
        title: sample.emotionLabel || "用户样本",
        subtitle: sample.modelName || "unknown model",
        description: sample.feedback || sample.assistantText || "暂无说明",
        axes: { ...(sample.adjustedAxes ?? {}) },
        tags: sample.tags,
        sourceLabel: "用户样本",
        enabled: Boolean(sample.enabledForLlmReference),
        sample,
      });
    }

    const knownEntryKeys = new Set(
      entries.map((entry) => normalizeEmotionKey(entry.title)),
    );

    for (const example of effectiveExamples.value) {
      if (formatEffectiveExampleSource(example) !== "default") {
        continue;
      }
      const emotionKey = normalizeEmotionKey(example.category);
      if (knownEntryKeys.has(emotionKey)) {
        continue;
      }
      entries.push({
        id: `effective:default:${emotionKey}:${entries.length}`,
        title: example.category || "默认参考",
        subtitle: "默认预览",
        description: example.input || "默认关键词参考",
        axes: extractEffectiveExampleAxes(example),
        tags: example.tags,
        sourceLabel: "默认预览",
        enabled: true,
      });
      knownEntryKeys.add(emotionKey);
    }

    return entries;
  });
  const llmReferenceSampleCount = computed(() =>
    llmReferenceEntries.value.filter((entry) => entry.enabled).length,
  );
  const savedDraftSources = computed<MotionDraftSource[]>(() =>
    llmReferenceEntries.value.flatMap((entry) => {
      const sample = entry.sample;
      if (!sample) {
        return [];
      }
      const rawAxisValues = { ...(sample.rawAxisValues ?? {}) };
      const adjustedAxes = {
        ...(sample.adjustedAxes ?? rawAxisValues),
      };
      return [{
        id: entry.id,
        sourceRecordId: sample.sourceRecordId,
        turnId: sample.turnId,
        messageId: sample.messageId,
        mode: sample.compiledSemanticMotion.mode,
        emotionLabel: entry.title || "reference",
        assistantText: sample.assistantText || entry.description,
        createdAt: sample.createdAt,
        sourceLabel: entry.sourceLabel,
        motionKind: sample.compiledSemanticMotion.kind,
        axes: adjustedAxes,
        rawAxisValues,
        explicitAxisIds: Object.keys(adjustedAxes),
        durationMs: sample.compiledSemanticMotion.timing.resolvedDurationMs,
        sample,
      }];
    }),
  );
  const selectedSavedSource = computed(() =>
    savedDraftSources.value.find((source) => source.id === selectedReferenceId.value)
      ?? savedDraftSources.value[0]
      ?? null,
  );
  const selectedDraftSource = computed<MotionDraftSource | null>(() => {
    if (activeSourceTab.value === "saved") {
      return selectedSavedSource.value;
    }
    return historyDraftSources.value.find(
      (source) => source.id === selectedRecordId.value,
    ) ?? historyDraftSources.value[0] ?? null;
  });
  const selectedMotionDiagnosticLines = computed(() =>
    buildMotionDiagnosticLines(selectedDraftSource.value),
  );
  const effectiveExampleCoverage = computed(() => {
    const groups = [
      { label: "neutral", keys: ["neutral"] },
      { label: "happy", keys: ["happy", "joy"] },
      { label: "angry", keys: ["angry"] },
      { label: "surprised", keys: ["surprised"] },
      { label: "confused / embarrassed", keys: ["confused", "embarrassed", "blush", "question"] },
    ];
    return groups.map((group) => {
      const matchedExample = effectiveExamples.value.find((example) =>
        group.keys.includes(normalizeEmotionKey(example.category)),
      );
      return {
        label: group.label,
        covered: Boolean(matchedExample),
        source: matchedExample ? formatEffectiveExampleSource(matchedExample) : "",
      };
    });
  });

  watch(
    historyDraftSources,
    (sources) => {
      if (!sources.length) {
        selectedRecordId.value = "";
        return;
      }
      if (!sources.some((source) => source.id === selectedRecordId.value)) {
        selectedRecordId.value = sources[0].id;
      }
    },
    { immediate: true },
  );

  watch(
    savedDraftSources,
    (sources) => {
      if (!sources.length) {
        selectedReferenceId.value = "";
        return;
      }
      if (!sources.some((source) => source.id === selectedReferenceId.value)) {
        selectedReferenceId.value = sources[0].id;
      }
    },
    { immediate: true },
  );

  return {
    activeSourceTab,
    currentProfile,
    effectiveExampleCoverage,
    effectiveExamples,
    formatAxisList,
    formatRecordTime,
    historyDraftSources,
    llmReferenceSampleCount,
    llmReferenceEntries,
    promptAxes,
    recentSemanticRecords,
    savedDraftSources,
    selectedDraftSource,
    selectedMotionDiagnosticLines,
    selectedRecordId,
    selectedReferenceId,
    savedSamples,
  };
}

function buildHistoryDraftSource(
  record: SemanticMotionPlaybackRecord,
  profile: SemanticAxisProfile | null,
): MotionDraftSource {
  const profileMatches = Boolean(
    profile
    && record.plan.model_id === profile.model_id
    && record.plan.profile_id === profile.profile_id
    && record.plan.profile_revision === profile.revision,
  );
  const base = {
    id: `record:${record.id}`,
    sourceRecordId: record.id,
    turnId: record.turnId ?? "",
    messageId: record.messageId,
    mode: record.mode,
    emotionLabel: record.emotionLabel || "motion",
    assistantText: record.assistantText || record.startReason,
    createdAt: record.createdAt,
    sourceLabel: formatMotionSourceLabel(
      record.motionSource,
      record.source,
      profileMatches,
    ),
    durationMs: record.plan.timing.duration_ms,
    record,
    ...(!profileMatches
      ? { error: profile
          ? "motion_tuning_history_profile_mismatch"
          : "motion_tuning_current_profile_unavailable" }
      : {}),
  } as const;
  const semanticMotion = record.semanticMotion;
  if (semanticMotion.kind === "sequence") {
    return {
      ...base,
      motionKind: "sequence",
      axes: {},
      explicitAxisIds: [],
    };
  }

  const rawAxisValues = {
    ...(record.diagnostics?.transformTrace?.rawAxisValues ?? {}),
  };
  if (!Object.keys(rawAxisValues).length) {
    return {
      ...base,
      motionKind: "pose",
      axes: {},
      rawAxisValues,
      explicitAxisIds: [],
    };
  }
  return {
    ...base,
    motionKind: "pose",
    axes: rawAxisValues,
    rawAxisValues,
    explicitAxisIds: Object.keys(rawAxisValues),
  };
}

function isSemanticMotionPlaybackRecord(
  record: DesktopMotionPlaybackRecord,
): record is SemanticMotionPlaybackRecord {
  return (
    record.payloadKind === "semantic_intent"
    && Boolean(record.plan)
    && record.plan.schema_version === SCHEMA_PARAMETER_PLAN_V3
  );
}

function formatMotionSourceLabel(
  motionSource: string | null | undefined,
  fallbackSource: string,
  profileMatches: boolean,
): string {
  const sourceLabels: Record<string, string> = {
    persona_effect: "Persona Effect",
    independent_provider: "独立动作模型",
  };
  const sourceLabel = sourceLabels[motionSource || ""]
    || fallbackSource
    || "历史动作";
  return profileMatches
    ? sourceLabel
    : `${sourceLabel} · 档案不匹配`;
}

function matchesCurrentProfileSample(
  sample: DesktopMotionTuningSample,
  currentProfile: SemanticAxisProfile | null,
): boolean {
  return matchesProfileIdentityScope(sample, currentProfile);
}

function formatEffectiveExampleSource(example: DesktopMotionTuningEffectiveExample): string {
  if (example.source === "desktop_motion_tuning_sample_store") {
    return "user";
  }
  return example.source || "default";
}

function extractEffectiveExampleAxes(
  example: DesktopMotionTuningEffectiveExample,
): Record<string, number> {
  const pose = example.output.motionSteps?.find((step) => Object.keys(step.axisValues).length);
  return { ...pose?.axisValues };
}

function normalizeEmotionKey(value: string): string {
  return String(value || "").trim().toLowerCase();
}

