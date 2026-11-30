export type Live2dFrameMetricStage =
  | "model_update"
  | "parameter_mixing"
  | "simulation"
  | "physics"
  | "pose"
  | "cubism_model_update"
  | "webgl_render";

type Live2dMetricName =
  | Live2dFrameMetricStage
  | "frame_duration"
  | "frame_interval";

interface MetricSeries {
  samples: Float64Array;
  count: number;
  totalMs: number;
  maxMs: number;
  droppedSampleCount: number;
  invalidSampleCount: number;
}

interface MetricDistribution {
  sampleCount: number;
  averageMs: number | null;
  p95Ms: number | null;
  maxMs: number | null;
  droppedSampleCount: number;
  invalidSampleCount: number;
}

interface Live2dFrameMetricsReport {
  runtimeInstanceId: string;
  captureId: number;
  valid: boolean;
  invalidReason: string | null;
  startedAtMs: number;
  endedAtMs: number;
  durationMs: number;
  frameCount: number;
  frame: {
    durationMs: MetricDistribution;
    intervalMs: MetricDistribution;
  };
  stages: Record<Live2dFrameMetricStage, MetricDistribution>;
}

export interface Live2dModelLoadMetrics {
  runtimeInstanceId: string;
  requestVersion: number;
  requestQueueWaitMs: number;
  cubismCoreLoadMs: number;
  sdkInitializationToReadyMs: number;
  requestToReadyMs: number;
  readyToFirstFrameMs: number;
  requestToFirstFrameMs: number;
}

interface Live2dPerformanceCaptureApi {
  runtimeInstanceId: string;
  lastFrameMetricsReport?: Live2dFrameMetricsReport;
  lastModelLoadMetrics?: Live2dModelLoadMetrics;
  start(): number;
}

declare global {
  interface Window {
    __ag99Live2DPerformanceCapture?: Live2dPerformanceCaptureApi;
  }
}

const REPORT_WINDOW_MS = 60_000;
const MIN_FRAME_SAMPLES_PER_WINDOW = 30;
const MAX_SAMPLES_PER_WINDOW = 4_096;
const METRIC_NAMES: readonly Live2dMetricName[] = [
  "frame_duration",
  "frame_interval",
  "model_update",
  "parameter_mixing",
  "simulation",
  "physics",
  "pose",
  "cubism_model_update",
  "webgl_render",
];
const FRAME_STAGES: readonly Live2dFrameMetricStage[] = [
  "model_update",
  "parameter_mixing",
  "simulation",
  "physics",
  "pose",
  "cubism_model_update",
  "webgl_render",
];
const METRICS_EVENT = "ag99live:live2d-frame-metrics";
const runtimeInstanceId = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;

function createMetricSeries(): MetricSeries {
  return {
    samples: new Float64Array(MAX_SAMPLES_PER_WINDOW),
    count: 0,
    totalMs: 0,
    maxMs: 0,
    droppedSampleCount: 0,
    invalidSampleCount: 0,
  };
}

class Live2dFrameMetrics {
  private series: Map<Live2dMetricName, MetricSeries> | null = null;
  private captureEnabled: boolean | null = null;
  private captureId = 0;
  private windowStartedAtMs: number | null = null;
  private frameStartedAtMs: number | null = null;
  private previousFrameStartedAtMs: number | null = null;
  private frameCount = 0;

  public startCapture(): number {
    this.captureId += 1;
    this.series = new Map(
      METRIC_NAMES.map((name) => [name, createMetricSeries()]),
    );
    this.captureEnabled = true;
    this.windowStartedAtMs = performance.now();
    this.frameStartedAtMs = null;
    this.previousFrameStartedAtMs = null;
    this.frameCount = 0;
    return this.captureId;
  }

  public beginFrame(): void {
    if (!this.isEnabled()) return;

    const nowMs = performance.now();
    if (this.windowStartedAtMs === null) {
      this.windowStartedAtMs = nowMs;
    }
    if (this.previousFrameStartedAtMs !== null) {
      this.recordSample("frame_interval", nowMs - this.previousFrameStartedAtMs);
    }
    this.frameStartedAtMs = nowMs;
    this.previousFrameStartedAtMs = nowMs;
  }

  public record(stage: Live2dFrameMetricStage, durationMs: number): void {
    this.recordSample(stage, durationMs);
  }

  public endFrame(): void {
    if (!this.isEnabled() || this.frameStartedAtMs === null) return;

    const endedAtMs = performance.now();
    this.recordSample("frame_duration", endedAtMs - this.frameStartedAtMs);
    this.frameStartedAtMs = null;
    this.frameCount += 1;

    if (
      this.windowStartedAtMs !== null
      && endedAtMs - this.windowStartedAtMs >= REPORT_WINDOW_MS
    ) {
      this.publishReport(endedAtMs);
    }
  }

  private isEnabled(): boolean {
    if (this.captureEnabled === null) {
      this.captureEnabled =
        document.documentElement.dataset.live2dPerformanceMetrics === "true";
      if (this.captureEnabled) {
        this.startCapture();
      }
    }
    return this.captureEnabled;
  }

  private recordSample(name: Live2dMetricName, durationMs: number): void {
    if (!this.isEnabled() || !this.series) {
      return;
    }

    const metric = this.series.get(name);
    if (!metric) return;
    if (!Number.isFinite(durationMs) || durationMs < 0) {
      metric.invalidSampleCount += 1;
      return;
    }
    if (metric.count >= metric.samples.length) {
      metric.droppedSampleCount += 1;
      return;
    }

    metric.samples[metric.count] = durationMs;
    metric.count += 1;
    metric.totalMs += durationMs;
    metric.maxMs = Math.max(metric.maxMs, durationMs);
  }

  private summarize(metric: MetricSeries): MetricDistribution {
    const sortedSamples = Array.from(
      metric.samples.subarray(0, metric.count),
    ).sort((left, right) => left - right);
    const p95Index = Math.max(0, Math.ceil(sortedSamples.length * 0.95) - 1);

    return {
      sampleCount: metric.count,
      averageMs: metric.count > 0 ? metric.totalMs / metric.count : null,
      p95Ms: metric.count > 0 ? sortedSamples[p95Index] : null,
      maxMs: metric.count > 0 ? metric.maxMs : null,
      droppedSampleCount: metric.droppedSampleCount,
      invalidSampleCount: metric.invalidSampleCount,
    };
  }

  private publishReport(endedAtMs: number): void {
    if (!this.series || this.windowStartedAtMs === null) return;

    const frameDuration = this.series.get("frame_duration")!;
    const frameInterval = this.series.get("frame_interval")!;
    const stages = Object.fromEntries(
      FRAME_STAGES.map((stage) => [stage, this.summarize(this.series!.get(stage)!)]),
    ) as Record<Live2dFrameMetricStage, MetricDistribution>;
    const sampleErrors = Array.from(this.series.values()).reduce(
      (total, metric) => ({
        dropped: total.dropped + metric.droppedSampleCount,
        invalid: total.invalid + metric.invalidSampleCount,
      }),
      { dropped: 0, invalid: 0 },
    );
    let invalidReason: string | null = null;
    if (sampleErrors.dropped > 0) {
      invalidReason = "sample_capacity_exceeded";
    } else if (sampleErrors.invalid > 0) {
      invalidReason = "invalid_sample_value";
    } else if (this.frameCount < MIN_FRAME_SAMPLES_PER_WINDOW) {
      invalidReason = "insufficient_frame_samples";
    }
    const report: Live2dFrameMetricsReport = {
      runtimeInstanceId,
      captureId: this.captureId,
      valid: invalidReason === null,
      invalidReason,
      startedAtMs: this.windowStartedAtMs,
      endedAtMs,
      durationMs: endedAtMs - this.windowStartedAtMs,
      frameCount: this.frameCount,
      frame: {
        durationMs: this.summarize(frameDuration),
        intervalMs: this.summarize(frameInterval),
      },
      stages,
    };

    this.captureEnabled = false;
    this.frameStartedAtMs = null;
    if (window.__ag99Live2DPerformanceCapture) {
      window.__ag99Live2DPerformanceCapture.lastFrameMetricsReport = report;
    }
    window.dispatchEvent(new CustomEvent(METRICS_EVENT, { detail: report }));
  }
}

export const live2dFrameMetrics = new Live2dFrameMetrics();

if (typeof window !== "undefined") {
  window.__ag99Live2DPerformanceCapture = {
    runtimeInstanceId,
    start: () => live2dFrameMetrics.startCapture(),
  };
}
