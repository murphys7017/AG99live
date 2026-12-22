import { roundTo } from "../utils/number.js";
import type {
  DesktopMotionPlaybackRecord,
} from "../types/desktop.js";
import type {
  MotionAxisSamplingTrace,
  PerformanceCompositionSignature,
  PerformanceScheduleTrace,
  PerformanceTimingEventTrace,
} from "../types/compiledSemanticMotion.js";
import type { MotionPlanPayload } from "../types/protocol.js";

type MotionDiagnosticRecord = DesktopMotionPlaybackRecord & {
  plan: MotionPlanPayload;
};

export interface MotionDiagnosticSource {
  record?: MotionDiagnosticRecord;
  error?: string;
}

type MotionVisibilitySummary = Record<string, unknown> & {
  axis_count?: number;
  parameter_count?: number;
  target_duration_ms?: number;
  max_delta_from_neutral?: number;
  neutralish_axis_count?: number;
  expressive_axis_count?: number;
  skeleton_groups?: string[];
  skeleton_groups_present?: string[];
  missing_skeleton_groups?: string[];
  outside_soft_range_axes?: string[];
  pose_descriptors?: string[];
};

export function formatRecordTime(record: { createdAt: string }): string {
  const date = new Date(record.createdAt);
  if (Number.isNaN(date.getTime())) {
    return record.createdAt;
  }
  return date.toLocaleTimeString();
}

export function formatAxisList(axes: Record<string, number>): string {
  return Object.keys(axes).join(", ");
}

export function buildMotionDiagnosticLines(source: MotionDiagnosticSource | null): string[] {
  const record = source?.record;
  if (!record) {
    return [];
  }
  const lines: string[] = source.error ? [`不可编辑: ${source.error}`] : [];
  const summary = (record.plan.summary ?? {}) as MotionVisibilitySummary;
  const diagnostics = record.diagnostics;
  const warningLines = uniqueStrings([
    ...(diagnostics?.warnings ?? []),
    ...(record.plan.diagnostics?.warnings ?? []),
  ]);
  appendMetric(lines, "轴", summary.axis_count ?? diagnostics?.semanticAxisCount);
  appendMetric(lines, "参数", summary.parameter_count ?? diagnostics?.compiledParameterCount);
  appendMetric(lines, "时长", summary.target_duration_ms ?? record.plan.timing.duration_ms, "ms");
  appendMetric(lines, "最大偏移", pickNumber(summary.max_delta_from_neutral, diagnostics?.maxDeltaFromNeutral));
  appendList(lines, "骨架", pickStringList(
    summary.skeleton_groups,
    summary.skeleton_groups_present,
    diagnostics?.skeletonGroups,
  ));
  appendList(lines, "缺骨架", pickStringList(summary.missing_skeleton_groups, diagnostics?.missingSkeletonGroups));
  appendMetric(lines, "soft内轴", pickNumber(summary.neutralish_axis_count, diagnostics?.neutralishAxisCount));
  appendMetric(lines, "表达轴", pickNumber(summary.expressive_axis_count, diagnostics?.expressiveAxisCount));
  appendList(lines, "越过soft轴", pickStringList(summary.outside_soft_range_axes));
  appendList(lines, "姿态描述", pickStringList(summary.pose_descriptors));
  appendList(lines, "关系图跳过", diagnostics?.relationSkippedExplicitTargets);
  appendPerformanceCompositionDiagnostics(lines, record);
  appendAxisSamplingDiagnostics(lines, record);
  appendPerformanceScheduleDiagnostics(lines, diagnostics?.transformTrace?.performanceSchedule);
  appendList(lines, "编译/计划警告", warningLines.slice(0, 8));
  return lines;
}

function appendPerformanceCompositionDiagnostics(
  lines: string[],
  record: MotionDiagnosticRecord,
): void {
  if (
    "semanticMotion" in record
    && record.semanticMotion
    && record.semanticMotion.kind === "sequence"
  ) {
    const stepCompositions = record.semanticMotion.steps
      .map((step) => step.diagnostics.performanceComposition)
      .filter((composition): composition is PerformanceCompositionSignature =>
        composition !== undefined);
    if (!stepCompositions.length) {
      return;
    }
    stepCompositions.forEach((composition, index) => {
      appendPerformanceComposition(lines, composition, `步骤 ${index + 1}`);
    });
    return;
  }
  const composition = record.diagnostics?.performanceComposition;
  if (!composition) {
    return;
  }
  appendPerformanceComposition(lines, composition);
}

function appendPerformanceComposition(
  lines: string[],
  composition: PerformanceCompositionSignature,
  prefix = "",
): void {
  const label = prefix ? `${prefix} ` : "";
  const primary = composition.primaryAxis
    ? `${composition.primaryAxis} ${composition.primaryDirection}`
    : "无主轴";
  lines.push(
    `${label}组成: ${primary} / 强度 ${roundTo(composition.intensity, 3)} / 骨架 ${composition.skeletonAlignment}`,
  );
  lines.push(
    `${label}参与: 头 ${roundTo(composition.headInvolvement, 3)}, 身 ${roundTo(composition.bodyInvolvement, 3)}, 眼神 ${roundTo(composition.gazeInvolvement, 3)}`,
  );
  appendList(lines, `${label}组成警告`, composition.warnings);
}

function appendAxisSamplingDiagnostics(
  lines: string[],
  record: MotionDiagnosticRecord,
): void {
  const trace = record.diagnostics?.transformTrace;
  if (
    "semanticMotion" in record
    && record.semanticMotion
    && record.semanticMotion.kind === "sequence"
  ) {
    trace?.sequenceSteps?.forEach((step, index) => {
      appendAxisSampling(lines, step.axisSampling, `步骤 ${index + 1}`);
    });
    return;
  }
  appendAxisSampling(lines, trace?.axisSampling);
}

function appendAxisSampling(
  lines: string[],
  sampling: Pick<MotionAxisSamplingTrace, "sharedRandom"> & {
    groupRandom?: Record<string, number>;
  } | undefined,
  prefix = "",
): void {
  if (!sampling) {
    return;
  }
  const label = prefix ? `${prefix} ` : "";
  const groupValues = Object.entries(sampling.groupRandom ?? {})
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([group, value]) => `${group} ${roundTo(value, 3)}`);
  lines.push(
    `${label}采样: shared ${roundTo(sampling.sharedRandom, 3)}${groupValues.length ? ` / ${groupValues.join(", ")}` : ""}`,
  );
}

function appendPerformanceScheduleDiagnostics(
  lines: string[],
  schedule: PerformanceScheduleTrace | undefined,
): void {
  if (!schedule) {
    return;
  }
  const semanticEventCount = schedule.events.filter((event) =>
    event.kind === "semantic_transition" || event.kind === "semantic_activation",
  ).length;
  const gazeEventCount = schedule.events.filter((event) =>
    event.kind.startsWith("gaze_"),
  ).length;
  const faceEventCount = schedule.events.filter((event) =>
    event.kind.startsWith("face_"),
  ).length;
  const hesitationEventCount = schedule.events.filter((event) =>
    event.kind.startsWith("hesitation_"),
  ).length;
  const speechEventCount = schedule.events.length
    - semanticEventCount
    - gazeEventCount
    - faceEventCount
    - hesitationEventCount;
  const keyframeNodeCount = schedule.parameterNodes.filter((node) =>
    node.trackKind === "keyframe",
  ).length;
  const speechNodeCount = schedule.parameterNodes.length - keyframeNodeCount;
  lines.push(
    `编排: ${schedule.phrases.length} phrase / ${schedule.semanticSteps.length} step / ${schedule.events.length} event / ${schedule.parameterNodes.length} node`,
  );
  lines.push(
    `事件来源: semantic ${semanticEventCount}, gaze ${gazeEventCount}, face ${faceEventCount}, hesitation ${hesitationEventCount}, speech ${speechEventCount}; 参数节点: keyframe ${keyframeNodeCount}, modulation ${speechNodeCount}`,
  );
  appendList(
    lines,
    "语音提示映射",
    schedule.speechCueMappings.map((mapping) => {
      const targets = mapping.targetPhraseIndices.length > 0
        ? mapping.targetPhraseIndices.map((index) => index + 1).join("/")
        : "无";
      return `#${mapping.cueIndex + 1} ${mapping.kind} ${mapping.position} source ${mapping.sourcePhraseIndex + 1} -> phrase ${targets} (${mapping.status}: ${mapping.reason})`;
    }),
  );
  appendList(lines, "编排决策", schedule.decisions);
  const nodesByEventId = new Map<string, typeof schedule.parameterNodes>();
  for (const node of schedule.parameterNodes) {
    const nodes = nodesByEventId.get(node.eventId) ?? [];
    nodes.push(node);
    nodesByEventId.set(node.eventId, nodes);
  }
  for (const event of schedule.events.slice(0, 10)) {
    const nodes = nodesByEventId.get(event.id) ?? [];
    lines.push(`${formatPerformanceEvent(event)} -> ${formatPerformanceNodes(nodes)}`);
  }
  if (schedule.events.length > 10) {
    lines.push(`编排事件其余 ${schedule.events.length - 10} 条已省略`);
  }
}

function formatPerformanceEvent(event: PerformanceTimingEventTrace): string {
  const source = event.stepIndex === undefined
    ? event.phraseIndices?.length
      ? `phrase ${event.phraseIndices.map((index) => index + 1).join("/")}`
      : event.kind
    : `step ${event.stepIndex + 1}`;
  const localAtMs = event.localAtMs === undefined ? "" : ` local ${event.localAtMs}ms`;
  const reason = event.hesitationReason ? ` reason ${event.hesitationReason}` : "";
  return `${event.kind} (${source}) / ${event.semanticAxisId} @${event.atMs}ms${localAtMs} transition ${event.transitionMs}ms${reason}`;
}

function formatPerformanceNodes(
  nodes: readonly PerformanceScheduleTrace["parameterNodes"][number][],
): string {
  if (!nodes.length) {
    return "无最终参数节点";
  }
  return nodes
    .map((node) => `${node.parameterId} ${node.trackKind}#${node.nodeIndex}`)
    .join(", ");
}

function appendMetric(
  lines: string[],
  label: string,
  value: unknown,
  suffix = "",
): void {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return;
  }
  lines.push(`${label}: ${roundTo(value, 3)}${suffix}`);
}

function appendList(lines: string[], label: string, value: unknown): void {
  if (!Array.isArray(value) || !value.length) {
    return;
  }
  const items = value
    .map((item) => String(item || "").trim())
    .filter(Boolean)
    .slice(0, 12);
  if (items.length) {
    lines.push(`${label}: ${items.join(", ")}`);
  }
}

function pickNumber(...values: unknown[]): number | undefined {
  for (const value of values) {
    if (typeof value === "number" && Number.isFinite(value)) {
      return value;
    }
  }
  return undefined;
}

function pickStringList(...values: unknown[]): string[] | undefined {
  for (const value of values) {
    if (Array.isArray(value)) {
      const items = uniqueStrings(value);
      if (items.length) {
        return items;
      }
    }
  }
  return undefined;
}

function uniqueStrings(value: readonly unknown[]): string[] {
  const seen = new Set<string>();
  const items: string[] = [];
  for (const item of value) {
    const text = String(item || "").trim();
    if (!text || seen.has(text)) {
      continue;
    }
    seen.add(text);
    items.push(text);
  }
  return items;
}
