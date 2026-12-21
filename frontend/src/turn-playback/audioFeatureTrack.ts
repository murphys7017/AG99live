import type {
  OutputAudioFeatureFrame,
  OutputAudioFeaturesPayload,
} from "../types/protocol.js";

const MAX_PENDING_TRACKS = 32;
const MAX_TRACK_FRAMES = 10_800;
const MAX_TOTAL_FRAMES = 24_000;
const PENDING_TRACK_TTL_MS = 10_000;
const MAX_FEATURE_HOLD_MS = 125;

export type AudioFeatureTrackStatus =
  | "pending"
  | "ready"
  | "unavailable"
  | "failed";

export type InitialAudioFeatureStatus = Exclude<AudioFeatureTrackStatus, "pending"> | "timeout";

interface AudioFeatureTrack {
  sequence: number;
  streamId: string;
  nextFeatureSeq: number;
  frames: OutputAudioFeatureFrame[];
  status: AudioFeatureTrackStatus;
  final: boolean;
  reason: string;
  updatedAtMs: number;
}

function segmentKey(turnId: string, messageId: string): string {
  return `${turnId.length}:${turnId}${messageId.length}:${messageId}`;
}

export function createAudioFeatureTrackStore() {
  const tracks = new Map<string, AudioFeatureTrack>();
  const segmentSequences = new Map<string, number>();
  const segmentHasAudio = new Map<string, boolean>();
  const expiredSegments = new Set<string>();
  const initialWaiters = new Map<
    string,
    Set<(status: InitialAudioFeatureStatus) => void>
  >();

  function resolveInitialWaiters(
    key: string,
    status: InitialAudioFeatureStatus,
  ): void {
    const waiters = initialWaiters.get(key);
    if (!waiters) return;
    initialWaiters.delete(key);
    for (const resolve of waiters) resolve(status);
  }

  function totalFrameCount(): number {
    let total = 0;
    for (const track of tracks.values()) total += track.frames.length;
    return total;
  }

  function prunePending(nowMs = performance.now()): void {
    for (const [key, track] of tracks) {
      if (
        !segmentSequences.has(key)
        && nowMs - track.updatedAtMs > PENDING_TRACK_TTL_MS
      ) {
        tracks.delete(key);
      }
    }
    while (
      [...tracks.keys()].filter((key) => !segmentSequences.has(key)).length
      > MAX_PENDING_TRACKS
    ) {
      const oldest = [...tracks.entries()]
        .filter(([key]) => !segmentSequences.has(key))
        .sort((left, right) => left[1].updatedAtMs - right[1].updatedAtMs)[0];
      if (!oldest) break;
      tracks.delete(oldest[0]);
    }
  }

  function registerSegment(
    turnId: string,
    messageId: string,
    sequence: number,
    hasAudio: boolean,
  ): void {
    const key = segmentKey(turnId, messageId);
    expiredSegments.delete(key);
    segmentSequences.set(key, sequence);
    segmentHasAudio.set(key, hasAudio);
    const track = tracks.get(key);
    if (!hasAudio || (track && track.sequence !== sequence)) {
      tracks.delete(key);
      return;
    }
    if (track) track.updatedAtMs = performance.now();
    prunePending();
  }

  function append(
    turnId: string,
    messageId: string,
    payload: OutputAudioFeaturesPayload,
  ): boolean {
    prunePending();
    const key = segmentKey(turnId, messageId);
    const sequence = segmentSequences.get(key);
    const hasAudio = segmentHasAudio.get(key);
    if (
      expiredSegments.has(key)
      || (sequence !== undefined && sequence !== payload.sequence)
      || (hasAudio !== undefined && !hasAudio)
    ) {
      return false;
    }

    let track = tracks.get(key);
    if (!track) {
      if (tracks.size >= MAX_PENDING_TRACKS && sequence === undefined) {
        return false;
      }
      if (payload.feature_seq !== 0) return false;
      track = {
        sequence: payload.sequence,
        streamId: payload.stream_id,
        nextFeatureSeq: 0,
        frames: [],
        status: "pending",
        final: false,
        reason: "",
        updatedAtMs: performance.now(),
      };
      tracks.set(key, track);
    }
    if (
      track.final
      || track.sequence !== payload.sequence
      || track.streamId !== payload.stream_id
      || track.nextFeatureSeq !== payload.feature_seq
    ) {
      return false;
    }
    if (
      payload.status === "ready"
      && (
        track.frames.length + payload.frames.length > MAX_TRACK_FRAMES
        || totalFrameCount() + payload.frames.length > MAX_TOTAL_FRAMES
        || (
          track.frames.length > 0
          && payload.frames.length > 0
          && payload.frames[0].frame_index
            !== track.frames[track.frames.length - 1].frame_index + 1
        )
      )
    ) {
      track.frames = [];
      track.status = "unavailable";
      track.final = true;
      track.reason = "audio_feature_track_capacity_or_order_invalid";
      track.updatedAtMs = performance.now();
      return false;
    }
    if (payload.status === "ready") {
      track.frames.push(...payload.frames);
      track.status = "ready";
      track.reason = "";
    } else {
      track.frames = [];
      track.status = payload.status;
      track.reason = payload.reason;
      track.final = true;
      expiredSegments.add(key);
    }
    track.nextFeatureSeq += 1;
    if (payload.status === "ready") track.final = payload.final;
    track.updatedAtMs = performance.now();
    if (track.status === "ready" && track.frames.length > 0) {
      resolveInitialWaiters(key, "ready");
    } else if (track.status === "unavailable" || track.status === "failed") {
      resolveInitialWaiters(key, track.status);
    }
    return true;
  }

  function getStatus(turnId: string, messageId: string): AudioFeatureTrackStatus {
    const key = segmentKey(turnId, messageId);
    if (expiredSegments.has(key)) {
      const status = tracks.get(key)?.status;
      return status === "failed" ? "failed" : "unavailable";
    }
    return tracks.get(key)?.status ?? "pending";
  }

  function waitForInitial(
    turnId: string,
    messageId: string,
    timeoutMs: number,
  ): Promise<InitialAudioFeatureStatus> {
    const key = segmentKey(turnId, messageId);
    if (expiredSegments.has(key)) return Promise.resolve("unavailable");
    const track = tracks.get(key);
    if (track?.status === "ready" && track.frames.length > 0) {
      return Promise.resolve("ready");
    }
    if (track?.status === "unavailable" || track?.status === "failed") {
      markUnavailable(turnId, messageId, track.status);
      return Promise.resolve(track.status);
    }
    return new Promise((resolve) => {
      let settled = false;
      const waiters = initialWaiters.get(key) ?? new Set();
      initialWaiters.set(key, waiters);
      const settle = (status: InitialAudioFeatureStatus) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        waiters.delete(settle);
        if (waiters.size === 0) initialWaiters.delete(key);
        resolve(status);
      };
      waiters.add(settle);
      const timer = setTimeout(() => {
        // The audio clock may start before the first analysis batch arrives.
        // A timeout only releases playback; it must not expire the track because
        // later feature batches can still drive lip sync for the same segment.
        settle("timeout");
      }, timeoutMs);
    });
  }

  function markUnavailable(
    turnId: string,
    messageId: string,
    initialStatus: InitialAudioFeatureStatus = "unavailable",
  ): void {
    const key = segmentKey(turnId, messageId);
    expiredSegments.add(key);
    const track = tracks.get(key);
    if (track) {
      track.frames = [];
      track.status = track.status === "failed" ? "failed" : "unavailable";
      track.final = true;
      track.reason = "audio_features_unavailable_at_playback_start";
      track.updatedAtMs = performance.now();
    }
    resolveInitialWaiters(key, initialStatus);
  }

  function sample(
    turnId: string,
    messageId: string,
    elapsedMs: number,
  ): OutputAudioFeatureFrame | null {
    if (!Number.isFinite(elapsedMs) || elapsedMs < 0) return null;
    const track = tracks.get(segmentKey(turnId, messageId));
    if (!track || track.status !== "ready" || track.frames.length === 0) {
      return null;
    }
    const frames = track.frames;
    let low = 0;
    let high = frames.length - 1;
    while (low < high) {
      const middle = Math.ceil((low + high) / 2);
      if (frames[middle].t_ms <= elapsedMs) low = middle;
      else high = middle - 1;
    }
    const previous = frames[low];
    if (elapsedMs < previous.t_ms) {
      return null;
    }
    const next = frames[low + 1];
    if (!next) {
      return elapsedMs - previous.t_ms <= MAX_FEATURE_HOLD_MS
        ? { ...previous, t_ms: elapsedMs }
        : null;
    }
    if (elapsedMs <= previous.t_ms) {
      return { ...previous };
    }
    const ratio = Math.min(
      1,
      (elapsedMs - previous.t_ms) / (next.t_ms - previous.t_ms),
    );
    const phaseDelta = Math.atan2(
      Math.sin(next.posture_phase - previous.posture_phase),
      Math.cos(next.posture_phase - previous.posture_phase),
    );
    return {
      frame_index: previous.frame_index,
      t_ms: elapsedMs,
      voiced: ratio < 0.5 ? previous.voiced : next.voiced,
      speech_energy: interpolate(previous.speech_energy, next.speech_energy, ratio),
      speech_emphasis: interpolate(previous.speech_emphasis, next.speech_emphasis, ratio),
      lip_sync_intensity: interpolate(previous.lip_sync_intensity, next.lip_sync_intensity, ratio),
      mouth_round: interpolate(previous.mouth_round, next.mouth_round, ratio),
      mouth_wide: interpolate(previous.mouth_wide, next.mouth_wide, ratio),
      speech_head_gain: interpolate(previous.speech_head_gain, next.speech_head_gain, ratio),
      speech_body_gain: interpolate(previous.speech_body_gain, next.speech_body_gain, ratio),
      posture_phase: (previous.posture_phase + phaseDelta * ratio + 2 * Math.PI)
        % (2 * Math.PI),
      posture_strength: interpolate(previous.posture_strength, next.posture_strength, ratio),
    };
  }

  function clearSegment(turnId: string, messageId: string): void {
    const key = segmentKey(turnId, messageId);
    tracks.delete(key);
    segmentSequences.delete(key);
    segmentHasAudio.delete(key);
    expiredSegments.delete(key);
    resolveInitialWaiters(key, "unavailable");
  }

  function clearTurn(turnId: string): void {
    const prefix = `${turnId.length}:${turnId}`;
    for (const key of tracks.keys()) {
      if (key.startsWith(prefix)) tracks.delete(key);
    }
    for (const key of segmentSequences.keys()) {
      if (key.startsWith(prefix)) {
        segmentSequences.delete(key);
        segmentHasAudio.delete(key);
      }
    }
    for (const key of expiredSegments) {
      if (key.startsWith(prefix)) expiredSegments.delete(key);
    }
    for (const key of initialWaiters.keys()) {
      if (key.startsWith(prefix)) resolveInitialWaiters(key, "unavailable");
    }
  }

  return {
    append,
    clearSegment,
    clearTurn,
    getStatus,
    markUnavailable,
    registerSegment,
    sample,
    waitForInitial,
  };
}

function interpolate(from: number, to: number, ratio: number): number {
  return from + (to - from) * ratio;
}
