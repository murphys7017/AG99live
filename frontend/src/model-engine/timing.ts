import type { DirectParameterPlanTiming } from "../types/protocol";
import {
  DEFAULT_MOTION_INTENT_DURATION_MS,
  MAX_MOTION_DURATION_MS,
  MIN_MOTION_DURATION_MS,
} from "./constants.js";
import type { MotionTimingResolution } from "../types/compiledSemanticMotion.js";

interface ResolveMotionTimingOptions {
  mode: "idle" | "expressive";
  source?: string;
  targetDurationMs?: number | null;
  speechActive?: boolean;
}

export function buildParameterPlanTiming(
  durationMsRaw: number,
  mode: "expressive" | "idle",
): DirectParameterPlanTiming {
  const clampedDurationMs = Math.max(400, Math.min(6000, Math.round(durationMsRaw)));
  return resolveMotionTiming({ mode, targetDurationMs: clampedDurationMs }).timing;
}

export function resolveMotionTiming(
  options: ResolveMotionTimingOptions,
): MotionTimingResolution {
  const syncedDuration = coerceTimelineDuration(options.targetDurationMs);
  let resolvedDurationMs = DEFAULT_MOTION_INTENT_DURATION_MS;
  let timingSource: MotionTimingResolution["timingSource"] = "default";

  if (syncedDuration !== null) {
    resolvedDurationMs = syncedDuration;
    timingSource = "audio_sync";
  }

  if (options.source === "idle_motion") {
    const durationMs = Math.max(3000, Math.min(resolvedDurationMs, 10000));
    const transitionMs = Math.round(durationMs * 0.28);
    return {
      timing: {
        duration_ms: durationMs,
        blend_in_ms: transitionMs,
        hold_ms: durationMs - transitionMs * 2,
        blend_out_ms: transitionMs,
      },
      resolvedDurationMs: durationMs,
      timingSource,
    };
  }

  if (options.mode === "idle") {
    const idleDurationMs =
      options.speechActive === true
        ? resolvedDurationMs
        : Math.max(480, Math.min(resolvedDurationMs, 2200));
    const minimumHoldMs = 120;
    const transitionBudget = Math.max(0, idleDurationMs - minimumHoldMs);
    let blendInMs = Math.min(
      420,
      Math.max(180, Math.round(idleDurationMs * 0.24)),
    );
    let blendOutMs = Math.min(
      360,
      Math.max(160, Math.round(idleDurationMs * 0.18)),
    );
    if (blendInMs + blendOutMs > transitionBudget) {
      const scale = transitionBudget / Math.max(1, blendInMs + blendOutMs);
      blendInMs = Math.max(80, Math.round(blendInMs * scale));
      blendOutMs = Math.max(80, transitionBudget - blendInMs);
    }
    return {
      timing: {
        duration_ms: idleDurationMs,
        blend_in_ms: blendInMs,
        hold_ms: Math.max(minimumHoldMs, idleDurationMs - blendInMs - blendOutMs),
        blend_out_ms: blendOutMs,
      },
      resolvedDurationMs: idleDurationMs,
      timingSource,
    };
  }

  let blendInMs = Math.max(
    80,
    Math.min(Math.round(resolvedDurationMs * 0.18), 360),
  );
  let blendOutMs = Math.max(
    120,
    Math.min(Math.round(resolvedDurationMs * 0.25), 520),
  );
  let holdMs = resolvedDurationMs - blendInMs - blendOutMs;

  if (holdMs < 120) {
    let shortage = 120 - holdMs;
    const reducibleOut = Math.max(blendOutMs - 120, 0);
    const reduceOut = Math.min(shortage, reducibleOut);
    blendOutMs -= reduceOut;
    shortage -= reduceOut;
    blendInMs = Math.max(80, blendInMs - shortage);
    holdMs = Math.max(120, resolvedDurationMs - blendInMs - blendOutMs);
  }

  return {
    timing: {
      duration_ms: resolvedDurationMs,
      blend_in_ms: blendInMs,
      hold_ms: holdMs,
      blend_out_ms: blendOutMs,
    },
    resolvedDurationMs,
    timingSource,
  };
}

function coerceTimelineDuration(value: number | null | undefined): number | null {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
    return null;
  }
  return Math.max(
    MIN_MOTION_DURATION_MS,
    Math.min(MAX_MOTION_DURATION_MS, Math.round(value)),
  );
}
