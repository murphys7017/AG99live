export type Live2dFrameMetricStage =
  | "model_update"
  | "parameter_mixing"
  | "simulation"
  | "webgl_render";

interface StageStats {
  count: number;
  totalMs: number;
  maxMs: number;
}

const REPORT_INTERVAL_FRAMES = 120;

class Live2dFrameMetrics {
  private readonly stages = new Map<Live2dFrameMetricStage, StageStats>();
  private frameCount = 0;
  private frameStartedAt = 0;
  private enabled: boolean | null = null;

  public beginFrame(): void {
    if (!this.isEnabled()) return;
    this.frameStartedAt = performance.now();
  }

  public record(stage: Live2dFrameMetricStage, durationMs: number): void {
    if (!this.isEnabled() || !Number.isFinite(durationMs) || durationMs < 0) return;
    const stats = this.stages.get(stage) ?? { count: 0, totalMs: 0, maxMs: 0 };
    stats.count += 1;
    stats.totalMs += durationMs;
    stats.maxMs = Math.max(stats.maxMs, durationMs);
    this.stages.set(stage, stats);
  }

  public endFrame(): void {
    if (!this.isEnabled() || this.frameStartedAt === 0) return;
    this.frameCount += 1;
    if (this.frameCount % REPORT_INTERVAL_FRAMES !== 0) return;
    const stages = Object.fromEntries(
      [...this.stages.entries()].map(([stage, stats]) => [stage, {
        averageMs: stats.totalMs / Math.max(1, stats.count),
        maxMs: stats.maxMs,
      }]),
    );
    window.dispatchEvent(new CustomEvent("ag99live:live2d-frame-metrics", {
      detail: { frameCount: this.frameCount, stages },
    }));
    this.stages.clear();
  }

  private isEnabled(): boolean {
    if (this.enabled === null) {
      this.enabled = document.documentElement.dataset.live2dPerformanceMetrics === "true";
    }
    return this.enabled;
  }
}

export const live2dFrameMetrics = new Live2dFrameMetrics();
