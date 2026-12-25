import type {
  DesktopRuntimeSnapshot,
  DesktopMotionPlaybackRecord,
  DesktopPttHookStatus,
} from "../../types/desktop.js";
import type { MotionResourcePayload } from "../../types/protocol.js";
import {
  buildDefaultModelEngineSettings,
  cloneModelEngineSettings,
} from "../../model-engine/settings.js";
import {
  buildDefaultLive2dPresentationSettings,
  cloneLive2dPresentationSettings,
} from "../../live2d-renderer/settings.js";
import { cloneSemanticParameterPlan } from "../../model-engine/planParser.js";
import { cloneCompiledSemanticMotion } from "../../model-engine/history/compiledSemanticMotionParser.js";
import { PERFORMANCE_SCHEDULE_TRACE_VERSION } from "../../types/compiledSemanticMotion.js";
import { DEFAULT_ADAPTER_ADDRESS } from "../../adapter-connection/core/address.js";
import {
  DEFAULT_PTT_KEY_BINDING,
  normalizePttKeyBinding,
} from "../../adapter-connection/core/pttKeyBinding.js";
import { cloneJson } from "../../utils/cloneJson.js";
import {
  isFiniteNumber,
  isObject,
  isPresent,
  normalizeOptionalInteger,
  normalizeOptionalText,
  normalizeStringArray,
  normalizeText,
} from "../../utils/guards.js";

function generatePublisherId(): string {
  return `pub-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

const globalPublisherId = generatePublisherId();
let globalRevision = 0;

export function nextSnapshotRevision(): number {
  globalRevision += 1;
  return globalRevision;
}

export function getPublisherId(): string {
  return globalPublisherId;
}

export const defaultSnapshot: DesktopRuntimeSnapshot = {
  _publisherId: getPublisherId(),
  _revision: nextSnapshotRevision(),
  adapterAddress: DEFAULT_ADAPTER_ADDRESS,
  desktopScreenshotOnSendEnabled: false,
  microphoneDeviceId: "",
  microphoneDevices: [],
  motionEngineSettings: buildDefaultModelEngineSettings(),
  live2dPresentationSettings: buildDefaultLive2dPresentationSettings(),
  motionPlaybackRecords: [],
  connectionState: "disconnected",
  connectionLabel: "未连接",
  connectionStatusMessage: "等待桌宠窗口启动。",
  aiState: "offline",
  micCapturing: false,
  microphoneStandby: false,
  pttModeEnabled: false,
  pttKeyBinding: DEFAULT_PTT_KEY_BINDING,
  pttHookStatus: {
    available: true,
    enabled: false,
    keycode: null,
    reason: "",
    updatedAt: "",
  },
  audioPlaying: false,
  lastUpdated: "",
  serverWsUrl: "",
  httpBaseUrl: "",
  stageMessage: "等待桌宠窗口同步当前运行状态。",
  lastSentText: "",
  lastAssistantText: "",
  lastTranscription: "",
  lastImageCount: 0,
  historyEntries: [],
  manualPreviewText: "",
  latestAssistantFeedback: {
    available: false,
    approved: false,
  },
};

export function safeNormalizeSnapshot(
  snapshot: unknown,
  source: string,
  previous?: DesktopRuntimeSnapshot,
): DesktopRuntimeSnapshot | null {
  try {
    if (!isObject(snapshot)) {
      throw new Error("snapshot_not_object");
    }
    return normalizeSnapshot(snapshot as unknown as DesktopRuntimeSnapshot, previous);
  } catch (error) {
    console.warn(`[DesktopBridge] ${source} snapshot rejected.`, error);
    return null;
  }
}

export function normalizeSnapshot(snapshot: DesktopRuntimeSnapshot, previous?: DesktopRuntimeSnapshot): DesktopRuntimeSnapshot {
  rejectUnsupportedRuntimeSnapshotFields(snapshot);
  if (typeof snapshot._publisherId !== "string" || !snapshot._publisherId.trim()) {
    throw new Error("runtime_snapshot_publisher_id_missing");
  }
  if (!Number.isInteger(snapshot._revision) || snapshot._revision < 0) {
    throw new Error("runtime_snapshot_revision_invalid");
  }
  const runtimeSnapshot = snapshot;
  const historyEntries = Array.isArray(snapshot.historyEntries)
    ? snapshot.historyEntries
    : [];
  const motionEngineSettings = previous
    && previous.motionEngineSettings === snapshot.motionEngineSettings
    ? previous.motionEngineSettings
    : cloneModelEngineSettings(snapshot.motionEngineSettings);
  const live2dPresentationSettings = previous
    && previous.live2dPresentationSettings === snapshot.live2dPresentationSettings
    ? previous.live2dPresentationSettings
    : cloneLive2dPresentationSettings(snapshot.live2dPresentationSettings);
  const pttKeyBinding = previous && previous.pttKeyBinding === snapshot.pttKeyBinding
    ? previous.pttKeyBinding
    : normalizePttKeyBinding(snapshot.pttKeyBinding);
  const pttHookStatus = previous && previous.pttHookStatus === snapshot.pttHookStatus
    ? previous.pttHookStatus
    : normalizePttHookStatus(snapshot.pttHookStatus);
  const latestAssistantFeedback = previous
    && previous.latestAssistantFeedback === snapshot.latestAssistantFeedback
    ? previous.latestAssistantFeedback
    : normalizeAssistantFeedbackState(snapshot.latestAssistantFeedback);
  return {
    ...defaultSnapshot,
    ...runtimeSnapshot,
    _publisherId: snapshot._publisherId.trim(),
    _revision: snapshot._revision,
    motionEngineSettings: previous
      && shallowEqual(previous.motionEngineSettings, motionEngineSettings)
      ? previous.motionEngineSettings
      : motionEngineSettings,
    live2dPresentationSettings: previous
      && shallowEqual(previous.live2dPresentationSettings, live2dPresentationSettings)
      ? previous.live2dPresentationSettings
      : live2dPresentationSettings,
    motionPlaybackRecords: previous && previous.motionPlaybackRecords === snapshot.motionPlaybackRecords
      ? previous.motionPlaybackRecords : Array.isArray(snapshot.motionPlaybackRecords)
      ? snapshot.motionPlaybackRecords.map(cloneMotionPlaybackRecord).filter(isPresent)
      : [],
    historyEntries: previous && previous.historyEntries === snapshot.historyEntries
      ? previous.historyEntries
      : previous && sameHistoryEntries(previous.historyEntries, historyEntries)
        ? previous.historyEntries
        : historyEntries.map((entry) => ({ ...entry })),
    pttKeyBinding: previous && shallowEqual(previous.pttKeyBinding, pttKeyBinding)
      ? previous.pttKeyBinding
      : pttKeyBinding,
    pttHookStatus: previous && shallowEqual(previous.pttHookStatus, pttHookStatus)
      ? previous.pttHookStatus
      : pttHookStatus,
    manualPreviewText: normalizeText(snapshot.manualPreviewText),
    latestAssistantFeedback: previous
      && shallowEqual(previous.latestAssistantFeedback, latestAssistantFeedback)
      ? previous.latestAssistantFeedback
      : latestAssistantFeedback,
  };
}

function sameHistoryEntries(
  previous: readonly DesktopRuntimeSnapshot["historyEntries"][number][],
  next: readonly DesktopRuntimeSnapshot["historyEntries"][number][],
): boolean {
  return previous.length === next.length && previous.every((entry, index) => {
    const candidate = next[index];
    return entry.id === candidate.id
      && entry.role === candidate.role
      && entry.timestamp === candidate.timestamp
      && entry.text === candidate.text;
  });
}

function shallowEqual<TValue extends object>(left: TValue, right: TValue): boolean {
  const leftKeys = Object.keys(left) as (keyof TValue)[];
  const rightKeys = Object.keys(right) as (keyof TValue)[];
  return leftKeys.length === rightKeys.length
    && leftKeys.every((key) => Object.is(left[key], right[key]));
}

function normalizeAssistantFeedbackState(
  value: unknown,
): DesktopRuntimeSnapshot["latestAssistantFeedback"] {
  if (!isObject(value)) {
    return { ...defaultSnapshot.latestAssistantFeedback };
  }
  return {
    available: Boolean(value.available),
    approved: Boolean(value.approved),
  };
}

function normalizePttHookStatus(value: unknown): DesktopPttHookStatus {
  if (!isObject(value)) {
    return { ...defaultSnapshot.pttHookStatus };
  }
  return {
    available: Boolean(value.available),
    enabled: Boolean(value.enabled),
    keycode: isFiniteNumber(value.keycode) ? Math.round(value.keycode) : null,
    reason: normalizeText(value.reason),
    updatedAt: normalizeText(value.updatedAt),
  };
}

function rejectUnsupportedRuntimeSnapshotFields(snapshot: DesktopRuntimeSnapshot): void {
  const unsupportedFields = [
    "selectedModelName",
    "selectedModelIconUrl",
    "selectedSemanticAxisProfile",
    "latestSemanticAxisProfileSaveResult",
    "runtimeSemanticAxisProfile",
    "motionTuningSamples",
    "activeSessionId",
    "activeSessionPhase",
    "activeSessionTextReady",
    "activeSessionAudioTerminal",
    "activeSessionMotionStarted",
    "activeSessionMotionCompleted",
    "activeSessionSynthFinished",
    "activeSessionTurnFinished",
  ].filter((field) => field in (snapshot as unknown as Record<string, unknown>));
  if (unsupportedFields.length) {
    throw new Error(
      `unsupported_runtime_snapshot_fields:${unsupportedFields.join(",")}`,
    );
  }
}

function cloneMotionPlaybackRecord(
  record: unknown,
): DesktopMotionPlaybackRecord | null {
  try {
    if (!isObject(record)) {
      return null;
    }
    const diagnostics = cloneMotionCompileDiagnostics(record.diagnostics);
    const playbackTurnId =
      normalizeOptionalText((record as Record<string, unknown>).playbackTurnId)
      ?? normalizeOptionalText((record as Record<string, unknown>).turnId)
      ?? null;
    const payloadKind = normalizeText(record.payloadKind);
    if (payloadKind === "semantic_motion_resource") {
      const motion = cloneMotionResourcePayload(record.motion);
      if (!motion) {
        console.warn("[DesktopBridge] invalid motion resource playback record ignored.");
        return null;
      }
      return {
        ...(record as unknown as DesktopMotionPlaybackRecord),
        payloadKind,
        messageId: normalizeText(record.messageId),
        playbackTurnId,
        motionSource: normalizeOptionalText(record.motionSource),
        emotionLabel: normalizeText(record.emotionLabel) || motion.emotion_label || motion.label || motion.motion_id,
        mode: payloadKind === "semantic_motion_resource" && record.mode === "idle"
          ? "idle"
          : "expressive",
        diagnostics: diagnostics as DesktopMotionPlaybackRecord["diagnostics"],
        motion,
        plan: null,
      } satisfies DesktopMotionPlaybackRecord;
    }
    if (payloadKind === "parameter_plan") {
      const plan = cloneSemanticParameterPlan(record.plan);
      if (!plan) {
        console.warn("[DesktopBridge] invalid parameter plan playback record ignored.", {
          schemaVersion: isObject(record.plan)
            ? normalizeText(record.plan.schema_version)
            : "",
        });
        return null;
      }
      return {
        ...(record as unknown as DesktopMotionPlaybackRecord),
        payloadKind,
        messageId: normalizeText(record.messageId),
        playbackTurnId,
        motionSource: normalizeOptionalText(record.motionSource),
        emotionLabel: normalizeText(record.emotionLabel) || plan.emotion_label,
        mode: plan.mode,
        diagnostics: diagnostics as DesktopMotionPlaybackRecord["diagnostics"],
        plan,
        semanticMotion: null,
        motion: null,
      } satisfies DesktopMotionPlaybackRecord;
    }
    if (
      payloadKind !== "semantic_intent"
      && payloadKind !== "speech_only"
    ) {
      console.warn("[DesktopBridge] unknown motion playback payload kind ignored.", {
        payloadKind,
      });
      return null;
    }
    if (
      payloadKind === "semantic_intent"
      && !hasCurrentPerformanceScheduleTrace(record.diagnostics)
    ) {
      console.warn("[DesktopBridge] stale parameter motion playback record discarded.", {
        payloadKind,
        version: resolvePerformanceScheduleTraceVersion(record.diagnostics),
      });
      return null;
    }
    const plan = cloneSemanticParameterPlan(record.plan);
    const semanticMotion = cloneCompiledSemanticMotion(record.semanticMotion);
    if (!plan || !semanticMotion) {
      console.warn("[DesktopBridge] invalid motion playback record ignored.", {
        schemaVersion: isObject(record.plan)
          ? normalizeText(record.plan.schema_version)
          : "",
      });
      return null;
    }
    return {
      ...(record as unknown as DesktopMotionPlaybackRecord),
      payloadKind,
      messageId: normalizeText(record.messageId),
      playbackTurnId,
      motionSource: normalizeOptionalText(record.motionSource),
      emotionLabel: normalizeText(record.emotionLabel) || plan.emotion_label,
      mode: plan.mode,
      diagnostics: diagnostics as DesktopMotionPlaybackRecord["diagnostics"],
      plan,
      semanticMotion,
      motion: null,
    } satisfies DesktopMotionPlaybackRecord;
  } catch (error) {
    console.warn("[DesktopBridge] motion playback record rejected.", error, record);
    return null;
  }
}

function cloneMotionResourcePayload(payload: unknown): MotionResourcePayload | null {
  if (!isObject(payload)) {
    return null;
  }
  const modelId = normalizeText(payload.model_id);
  const motionId = normalizeText(payload.motion_id);
  const group = normalizeText(payload.group);
  const file = normalizeText(payload.file);
  const index = normalizeRequiredInteger(payload.index);
  const priority = normalizeRequiredInteger(payload.priority);
  if (!modelId || !motionId || !group || !file || index === null || priority === null) {
    return null;
  }
  return {
    model_id: modelId,
    motion_id: motionId,
    group,
    index,
    file,
    label: normalizeText(payload.label),
    emotion_label: normalizeText(payload.emotion_label),
    duration_ms: normalizeNullableInteger(payload.duration_ms),
    priority,
    summary: isObject(payload.summary)
      ? { source: normalizeOptionalText(payload.summary.source) ?? undefined }
      : undefined,
  };
}

function normalizeRequiredInteger(value: unknown): number | null {
  if (!isFiniteNumber(value)) {
    return null;
  }
  return Math.max(0, Math.round(value));
}

function normalizeNullableInteger(value: unknown): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (!isFiniteNumber(value)) {
    return null;
  }
  return Math.max(0, Math.round(value));
}

function cloneMotionCompileDiagnostics(
  diagnostics: unknown,
): DesktopMotionPlaybackRecord["diagnostics"] {
  if (!isObject(diagnostics)) {
    return null;
  }
  const compiledParameterCount = normalizeCompiledParameterCount(diagnostics);
  return {
    usedActionLibrary: Boolean(diagnostics.usedActionLibrary),
    compiledParameterCount,
    timingSource: normalizeTimingSource(diagnostics.timingSource),
    resolvedMode: normalizeMotionMode(diagnostics.resolvedMode),
    source: normalizeOptionalText(diagnostics.source),
    warnings: normalizeStringArray(diagnostics.warnings),
    primaryAxes: normalizeStringArray(diagnostics.primaryAxes),
    hintAxes: normalizeStringArray(diagnostics.hintAxes),
    derivedAxes: normalizeStringArray(diagnostics.derivedAxes),
    availableDerivedAxes: normalizeStringArray(diagnostics.availableDerivedAxes),
    appliedDerivedAxes: normalizeStringArray(diagnostics.appliedDerivedAxes),
    runtimeAxes: normalizeStringArray(diagnostics.runtimeAxes),
    forbiddenAxes: normalizeStringArray(diagnostics.forbiddenAxes),
    invalidAxes: normalizeStringArray(diagnostics.invalidAxes),
    compiledParameters: normalizeStringArray(diagnostics.compiledParameters),
    intensityApplied: Boolean(diagnostics.intensityApplied),
    motionIntensityScale: isFiniteNumber(diagnostics.motionIntensityScale)
      ? diagnostics.motionIntensityScale
      : 1,
    activeGroups: normalizeStringArray(diagnostics.activeGroups),
    skeletonGroups: normalizeStringArray(diagnostics.skeletonGroups),
    missingSkeletonGroups: normalizeStringArray(diagnostics.missingSkeletonGroups),
    maxDeltaFromNeutral: isFiniteNumber(diagnostics.maxDeltaFromNeutral)
      ? diagnostics.maxDeltaFromNeutral
      : undefined,
    neutralishAxisCount: normalizeOptionalInteger(diagnostics.neutralishAxisCount),
    expressiveAxisCount: normalizeOptionalInteger(diagnostics.expressiveAxisCount),
    semanticAxisCount: normalizeOptionalInteger(diagnostics.semanticAxisCount),
    failureStage: normalizeOptionalText(diagnostics.failureStage),
    relationSkippedExplicitTargets: normalizeStringArray(diagnostics.relationSkippedExplicitTargets),
    performanceComposition: isObject(diagnostics.performanceComposition)
      ? cloneJson(diagnostics.performanceComposition) as unknown as NonNullable<
          DesktopMotionPlaybackRecord["diagnostics"]
        >["performanceComposition"]
      : undefined,
    transformTrace: isObject(diagnostics.transformTrace)
      ? cloneJson(diagnostics.transformTrace) as NonNullable<
          DesktopMotionPlaybackRecord["diagnostics"]
        >["transformTrace"]
      : undefined,
  };
}

function hasCurrentPerformanceScheduleTrace(diagnostics: unknown): boolean {
  if (!isObject(diagnostics) || !isObject(diagnostics.transformTrace)) {
    return false;
  }
  const schedule = diagnostics.transformTrace.performanceSchedule;
  if (schedule === undefined) {
    return false;
  }
  if (!isObject(schedule) || schedule.version !== PERFORMANCE_SCHEDULE_TRACE_VERSION) {
    return false;
  }
  return Array.isArray(schedule.phrases)
    && Array.isArray(schedule.semanticSteps)
    && Array.isArray(schedule.estimatedAlignments)
    && Array.isArray(schedule.decisions)
    && schedule.decisions.every((decision) => typeof decision === "string")
    && Array.isArray(schedule.events)
    && schedule.events.every(isCompatiblePerformanceEvent)
    && Array.isArray(schedule.parameterNodes)
    && schedule.parameterNodes.every(isCompatiblePerformanceNode);
}

// The producer owns full trace semantics. This boundary only rejects records
// that cannot be safely rendered by Motion Lab.
function isCompatiblePerformanceEvent(event: unknown): boolean {
  return isObject(event)
    && typeof event.id === "string"
    && Boolean(event.id.trim())
    && (
      event.kind === "semantic_transition"
      || event.kind === "semantic_activation"
      || event.kind === "speech_start"
      || event.kind === "speech_phrase"
      || event.kind === "speech_release"
      || event.kind === "gaze_lead"
      || event.kind === "gaze_dwell"
      || event.kind === "gaze_transfer"
      || event.kind === "gaze_release"
      || event.kind === "face_enter"
      || event.kind === "face_settle"
      || event.kind === "face_transfer"
      || event.kind === "face_release"
      || event.kind === "hesitation_hold"
      || event.kind === "hesitation_resume"
    )
    && typeof event.semanticAxisId === "string"
    && Boolean(event.semanticAxisId.trim())
    && isFiniteNumber(event.atMs)
    && isFiniteNumber(event.transitionMs)
    && (event.localAtMs === undefined || isFiniteNumber(event.localAtMs))
    && (event.stepIndex === undefined || Number.isInteger(event.stepIndex))
    && (
      event.phraseIndices === undefined
      || (
        Array.isArray(event.phraseIndices)
        && event.phraseIndices.every((index) => Number.isInteger(index))
      )
    );
}

function isCompatiblePerformanceNode(node: unknown): boolean {
  return isObject(node)
    && typeof node.parameterId === "string"
    && Boolean(node.parameterId.trim())
    && (node.trackKind === "keyframe" || node.trackKind === "speech_modulation")
    && Number.isInteger(node.nodeIndex)
    && typeof node.eventId === "string"
    && Boolean(node.eventId.trim());
}

function resolvePerformanceScheduleTraceVersion(diagnostics: unknown): string {
  if (!isObject(diagnostics) || !isObject(diagnostics.transformTrace)) {
    return "missing";
  }
  const schedule = diagnostics.transformTrace.performanceSchedule;
  return isObject(schedule) ? normalizeText(schedule.version) || "missing" : "invalid";
}

function normalizeCompiledParameterCount(
  diagnostics: Record<string, unknown>,
): number {
  if (isFiniteNumber(diagnostics.compiledParameterCount)) {
    return Math.max(0, Math.round(diagnostics.compiledParameterCount));
  }
  return 0;
}

function normalizeTimingSource(
  value: unknown,
): NonNullable<DesktopMotionPlaybackRecord["diagnostics"]>["timingSource"] {
  const normalized = normalizeText(value);
  if (normalized === "manual" || normalized === "audio_sync") {
    return normalized;
  }
  return "default";
}

function normalizeMotionMode(value: unknown): DesktopMotionPlaybackRecord["mode"] {
  const normalized = normalizeText(value);
  if (normalized === "expressive") {
    return "expressive";
  }
  return "idle";
}
