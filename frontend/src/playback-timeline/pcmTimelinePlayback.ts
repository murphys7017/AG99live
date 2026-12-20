import type { PlaybackTimelineAudioLipSyncSink } from "./audioLipSyncCoordinator.js";
import type { PlaybackTimelineRuntime } from "./playbackTimelineRuntime.js";
import type { PcmOutputSession } from "./pcmOutputSession.js";
import type { SpeechOutputRuntime } from "./speechOutputRuntime.js";
import { reportLatencyStage } from "../adapter-connection/runtime/latency.js";

const INITIAL_AUDIO_FEATURE_WAIT_MS = 120;

export class PcmSegmentPlaybackError extends Error {
  constructor(reason: string, readonly cause?: unknown) {
    super(reason);
  }
}

export interface PcmTimelineStream {
  /** Resolves after the segment has crossed the shared audio start gate. */
  readonly started: Promise<void>;
  readonly completed: Promise<void>;
  readonly readyForNext: Promise<void>;
  append(sampleOffset: number, samples: Float32Array): Promise<void>;
  finish(totalSamples: number, status: "completed" | "failed", reason?: string): Promise<void>;
}

interface ActiveStream {
  turnId: string;
  messageId: string;
  output: PcmOutputSession;
  lipSync: PlaybackTimelineAudioLipSyncSink | null;
  productionFailure: string | null;
  terminal: boolean;
  finished: boolean;
  completed: Promise<void>;
}

/** Binds PCM to the existing timeline; never creates another Turn or playback clock. */
export function createPcmTimelinePlayback<TMotion>(options: {
  runtime: PlaybackTimelineRuntime<TMotion>;
  speechOutput: SpeechOutputRuntime;
  waitForInitialAudioFeatures(
    turnId: string,
    messageId: string,
    timeoutMs: number,
  ): Promise<boolean>;
  createLipSyncSink(turnId: string, messageId: string): PlaybackTimelineAudioLipSyncSink;
  onPreparing(): void;
  onStarted(turnId: string, durationMs: number | null): void;
  onEnded(turnId: string, messageId: string): void;
  onFailed(reason: string, turnId: string, messageId: string): void;
}) {
  let active: ActiveStream | null = null;
  let last: ActiveStream | null = null;
  const streams = new Set<ActiveStream>();

  function settle(stream: ActiveStream, terminal: "completed" | "failed" | "interrupted", reason: string): void {
    if (stream.terminal) return;
    stream.terminal = true;
    if (terminal === "completed") reportLatencyStage("pcm_drained", stream.turnId, null, stream.messageId);
    const errors: unknown[] = [];
    try {
      if (terminal === "completed") stream.lipSync?.completeAfterAudioEnded();
      else if (terminal === "interrupted") {
        if (stream.lipSync?.interrupt) stream.lipSync.interrupt(reason);
        else stream.lipSync?.stop();
      } else stream.lipSync?.failAfterAudioError();
    } catch (error) { errors.push(error); }
    try {
      if (stream.lipSync?.dispose) stream.lipSync.dispose();
      else stream.lipSync?.stop();
    } catch (error) { errors.push(error); }
    try {
      stream.output.dispose();
    } catch (error) { errors.push(error); }
    streams.delete(stream);
    const wasActive = active === stream;
    if (wasActive) active = null;
    if (terminal === "interrupted") {
      for (const pending of [...streams]) {
        if (pending !== active) settle(pending, "interrupted", reason);
      }
    }
    try {
      if (terminal === "failed") options.onFailed(reason, stream.turnId, stream.messageId);
      else if (wasActive) options.onEnded(stream.turnId, stream.messageId);
    } catch (error) { errors.push(error); }
    // Terminal projection can synchronously release the next segment. Release
    // our resources first so it cannot collide with the previous PCM owner.
    try {
      options.runtime.markAudioTimelineTerminal(stream.turnId, stream.messageId, terminal, reason);
    } catch (error) { errors.push(error); }
    if (errors.length) throw errors[0];
  }

  async function open(turnId: string, messageId: string): Promise<PcmTimelineStream> {
    if (!turnId.trim() || !messageId.trim()) throw new Error("pcm_timeline_identity_missing");
    const previous = last && !last.terminal ? last : active;
    if (previous?.productionFailure) {
      throw new Error("pcm_timeline_previous_production_failed");
    }
    if ((previous && (!previous.finished || previous.turnId !== turnId))
      || streams.size >= 2
      || (!previous && options.runtime.findOpenAudioTimelineSegments().length)) {
      throw new Error("pcm_timeline_previous_audio_unsettled");
    }
    reportLatencyStage("pcm_prepare_start", turnId, null, messageId);
    const notBefore = previous?.output.getScheduledEndTime();
    let output: PcmOutputSession;
    try {
      output = options.speechOutput.attachPcm(
        { turnId, messageId },
        notBefore,
        async () => {
          await options.waitForInitialAudioFeatures(
            turnId,
            messageId,
            INITIAL_AUDIO_FEATURE_WAIT_MS,
          );
        },
      );
    } catch (error) {
      options.onFailed("pcm_device_attach_failed", turnId, messageId);
      throw new PcmSegmentPlaybackError("pcm_device_attach_failed", error);
    }
    const stream: ActiveStream = {
      turnId, messageId, output,
      lipSync: null,
      productionFailure: null,
      terminal: false,
      finished: false,
      completed: Promise.resolve(),
    };
    streams.add(stream);
    last = stream;
    // Observe both promises immediately; cancellation during preparation must
    // not leave an unhandled rejection or a later callback for the next segment.
    const audible = output.started.then((atMs) => {
      // Audio is already scheduled on the device clock. Wait only to transfer
      // presentation ownership; do not defer scheduling to the ended callback.
      if (stream.terminal) throw new PcmSegmentPlaybackError("pcm_timeline_stopped");
      const durationMs = output.clock.getDurationMs();
      if (!options.runtime.markAudioTimelineStarted(turnId, messageId, atMs, durationMs, output.clock)) {
        throw new Error("pcm_timeline_start_rejected");
      }
      active = stream;
      reportLatencyStage("pcm_first_sample", turnId, null, messageId, atMs);
      options.onStarted(turnId, durationMs);
    });
    const started = audible.then(async () => {
      if (previous) await previous.completed.catch(() => undefined);
      if (stream.terminal) return;
      stream.lipSync = options.createLipSyncSink(turnId, messageId);
      stream.lipSync.attachAudio({
        audioUrl: null, clock: output.clock,
        isCurrentAudio: () => active === stream && !stream.terminal,
      });
      await stream.lipSync.prepare();
      if (stream.terminal) return;
      options.runtime.startLipSyncTimelineSink(turnId, messageId, () => {
        stream.lipSync?.start();
      });
    });
    const completed = (async () => {
      await output.completed;
      await started;
      if (stream.terminal) return;
      const failure = stream.productionFailure;
      settle(stream, failure ? "failed" : "completed", failure ?? "audio_playback_completed");
      if (failure) throw new Error(failure);
    })().catch((error: unknown) => {
      if (!stream.terminal) settle(stream, "failed", "pcm_timeline_playback_failed");
      throw error;
    });
    void started.catch(() => {
      try {
        if (!stream.terminal) settle(stream, "failed", "pcm_timeline_start_failed");
      } catch (error) {
        console.error("[PcmTimeline] start failure cleanup failed.", error);
      }
    });
    void completed.catch(() => undefined);
    stream.completed = completed;
    try {
      if (!previous) options.onPreparing();
      let preparation: Promise<void> = Promise.resolve();
      const accepted = options.runtime.startAudioTimelineSink(turnId, messageId, {
        scheduledWaitMs: output.getScheduledWaitMs(),
        start: () => {
          preparation = output.prepare();
          void preparation.catch(() => undefined);
          return true;
        },
        onInterrupt: (reason) => settle(stream, "interrupted", reason),
      });
      if (accepted === false) throw new Error("pcm_timeline_sink_rejected");
      options.runtime.attachAudioTimelineClock(turnId, messageId, output.clock);
      try { await preparation; }
      catch (error) { throw new PcmSegmentPlaybackError("pcm_device_prepare_failed", error); }
      if (stream.terminal) throw new DOMException("PCM playback interrupted.", "AbortError");
      reportLatencyStage("pcm_prepare_end", turnId, null, messageId);
    } catch (error) {
      settle(stream, "failed", "pcm_timeline_prepare_failed");
      throw error;
    }
    return {
      started: audible,
      completed,
      get readyForNext() {
        // Read after finish(): failed production must drain and settle, never
        // release another segment merely because its partial audio started.
        return (stream.productionFailure ? completed : started).catch(error => {
          if (!stream.terminal) throw error;
        });
      },
      async append(offset, pcm) {
        if (stream.terminal) throw new PcmSegmentPlaybackError("pcm_timeline_stopped");
        try {
          await output.append(offset, pcm);
        } catch (error) {
          settle(stream, "failed", "pcm_timeline_chunk_failed");
          throw new PcmSegmentPlaybackError("pcm_timeline_chunk_failed", error);
        }
      },
      async finish(totalSamples, status, reason = "") {
        if (stream.terminal) throw new PcmSegmentPlaybackError("pcm_timeline_stopped");
        try {
          if (status !== "completed" && status !== "failed") throw new Error("pcm_timeline_status_invalid");
          if (status === "failed" && !reason.trim()) throw new Error("pcm_timeline_failure_reason_missing");
          stream.productionFailure = status === "failed" ? reason : null;
          await output.finish(totalSamples);
          if (stream.terminal) throw new PcmSegmentPlaybackError("pcm_timeline_stopped");
          stream.finished = true;
          options.runtime.markAudioTimelineDuration(turnId, messageId, output.clock.getDurationMs());
        } catch (error) {
          if (stream.terminal) throw new PcmSegmentPlaybackError("pcm_timeline_stopped", error);
          settle(stream, "failed", "pcm_timeline_end_invalid");
          throw new PcmSegmentPlaybackError("pcm_timeline_end_invalid", error);
        }
      },
    };
  }

  return { open, isActive: () => streams.size > 0 };
}
