export type MotionPlaybackClockSource =
  | "audio"
  | "audio_tail_continuation"
  | "audio_pending"
  | "synthetic"
  | "audio_unavailable";
export type MotionPlaybackClockPhase =
  | "preparing"
  | "ready"
  | "playing"
  | "paused"
  | "terminal";

export interface MotionPlaybackClockContext {
  timelineId: string;
  turnId: string | null;
  messageId: string;
  source: MotionPlaybackClockSource;
  phase: MotionPlaybackClockPhase;
  startedAtMs: number | null;
  currentTimeMs: number;
  durationMs: number | null;
}

export type MotionTimelinePreparationResult =
  | {
    status: "prepared";
    source: "queued_motion";
  }
  | {
    status: "not_applicable";
    reason: string;
  }
  | {
    status: "failed";
    reason: string;
    source?: "queued_motion";
  };

function positiveDurationMs(value: number | null): number | null {
  return typeof value === "number" && Number.isFinite(value) && value > 0
    ? Math.round(value)
    : null;
}

export function resolvePlaybackTargetDurationMs(
  clock: MotionPlaybackClockContext | null | undefined,
  minRemainingDurationMs: number,
): number | null {
  if (!clock || clock.source === "audio_unavailable") {
    return null;
  }
  const durationMs = positiveDurationMs(clock.durationMs);
  if (durationMs === null) {
    return null;
  }
  if (clock.phase !== "playing" && clock.phase !== "paused") {
    return durationMs;
  }
  const currentTimeMs = Number.isFinite(clock.currentTimeMs)
    ? Math.max(0, Math.round(clock.currentTimeMs))
    : 0;
  return Math.max(minRemainingDurationMs, durationMs - currentTimeMs);
}
