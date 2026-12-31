export type PmxActionState =
  | "idle"
  | "gaze"
  | "touch"
  | "drag"
  | "release"
  | "speaking"
  | "explicit_gesture"
  | "sleep";

export interface PmxActionDirectorOptions {
  onStateChanged: (state: PmxActionState) => void;
  releaseDurationMs?: number;
}

export interface PmxActionDirector {
  readonly state: PmxActionState;
  request(state: PmxActionState, durationMs?: number): boolean;
  release(reason?: string): void;
  reset(reason?: string): void;
  dispose(): void;
}

const ACTION_PRIORITY: Record<PmxActionState, number> = {
  idle: 0,
  gaze: 10,
  speaking: 20,
  touch: 40,
  release: 50,
  explicit_gesture: 60,
  drag: 80,
  sleep: 5,
};

const DEFAULT_RELEASE_DURATION_MS = 180;

/**
 * Owns PMX interaction state and precedence.
 *
 * The director deliberately does not touch Babylon, bones, Morphs or physics.
 * The PMX action runtime remains the single final pose writer.
 */
export function createPmxActionDirector(
  options: PmxActionDirectorOptions,
): PmxActionDirector {
  let state: PmxActionState = "idle";
  let releaseTimer: ReturnType<typeof setTimeout> | null = null;
  let revision = 0;
  let disposed = false;
  const releaseDurationMs = normalizeDuration(
    options.releaseDurationMs ?? DEFAULT_RELEASE_DURATION_MS,
  );

  function clearReleaseTimer(): void {
    if (releaseTimer !== null) {
      clearTimeout(releaseTimer);
      releaseTimer = null;
    }
  }

  function publish(nextState: PmxActionState): void {
    if (state === nextState) return;
    state = nextState;
    options.onStateChanged(nextState);
  }

  function request(nextState: PmxActionState, durationMs?: number): boolean {
    if (disposed) return false;

    const currentPriority = ACTION_PRIORITY[state];
    const nextPriority = ACTION_PRIORITY[nextState];
    if (nextPriority < currentPriority) {
      return false;
    }

    if (nextState === "release") {
      release("requested");
      return true;
    }

    clearReleaseTimer();
    const actionRevision = ++revision;
    publish(nextState);
    if (durationMs !== undefined) {
      releaseTimer = setTimeout(() => {
        releaseTimer = null;
        if (
          disposed
          || actionRevision !== revision
          || state !== nextState
        ) {
          return;
        }
        release(`${nextState}_completed`);
      }, normalizeDuration(durationMs));
    }
    return true;
  }

  function release(_reason = "released"): void {
    if (disposed) return;
    clearReleaseTimer();
    if (state === "idle" || state === "gaze" || state === "speaking") {
      return;
    }

    const releaseRevision = ++revision;
    publish("release");
    releaseTimer = setTimeout(() => {
      releaseTimer = null;
      if (disposed || releaseRevision !== revision || state !== "release") return;
      publish("idle");
    }, releaseDurationMs);
  }

  function reset(_reason = "reset"): void {
    if (disposed) return;
    clearReleaseTimer();
    revision += 1;
    publish("idle");
  }

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    clearReleaseTimer();
    revision += 1;
    if (state !== "idle") {
      state = "idle";
      options.onStateChanged("idle");
    }
  }

  return {
    get state() {
      return state;
    },
    request,
    release,
    reset,
    dispose,
  };
}

function normalizeDuration(value: number): number {
  return Number.isFinite(value)
    ? Math.max(0, Math.min(5000, Math.round(value)))
    : DEFAULT_RELEASE_DURATION_MS;
}
