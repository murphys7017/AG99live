import type { PlaybackTimelineAudioSink } from "../playback-timeline/audioSink.js";
import {
  createPlaybackTimelineAudioLipSyncSink,
  type PlaybackTimelineAudioLipSyncSink,
} from "../playback-timeline/audioLipSyncCoordinator.js";
import {
  createPlaybackTimelineAudioSegmentSink,
} from "../playback-timeline/audioSegmentPlaybackSink.js";
import {
  createPlaybackTimelineAudioSegmentRunner,
} from "../playback-timeline/audioSegmentTimelineRunner.js";
import type {
  PlaybackTimelineAudioControl,
  PlaybackTimelineAudioSegmentIdentity,
} from "../playback-timeline/audioPlaybackControl.js";
import {
  createPlaybackTimelineLipSyncRuntime,
  type PlaybackTimelineLipSyncRuntime,
  type PlaybackTimelineLipSyncRuntimeCallbacks,
} from "../playback-timeline/lipSyncSink.js";
import type {
  PlaybackTimelineRuntime,
} from "../playback-timeline/playbackTimelineRuntime.js";
import { createLive2DLipSyncTimelineSink } from "../live2d/lipSyncTimelineSink.js";
import type { OutputSegmentMotionExecutionPayload } from "../types/motion.js";
import type { SpeechOutputRuntime } from "../playback-timeline/speechOutputRuntime.js";
import { createPcmTimelinePlayback } from "../playback-timeline/pcmTimelinePlayback.js";
import { reportLatencyStage } from "../adapter-connection/runtime/latency.js";
import type { Live2dRuntimePort } from "../live2d/runtimePort.js";
import type { TurnPlaybackSessionPort } from "../turn-playback/sessionStorePort.js";
import type { PlaybackTimelineLipSyncSink } from "../playback-timeline/lipSyncSink.js";

export interface ConversationPlaybackAudioPresentation {
  reportAudioPlaybackPreparing(): void;
  reportAudioPlaybackStarted(turnId: string | null, durationMs: number | null): void;
  reportAudioPlaybackEnded(turnId?: string | null, messageId?: string): void;
  reportAudioPlaybackFailed(reason: string, turnId?: string | null, messageId?: string): void;
  reportPlaybackHistory(text: string): void;
}

export interface ConversationPlaybackAudioRuntime extends PlaybackTimelineAudioControl {
  releaseAudioForTimelinePlayback(
    audioUrl: string,
    messageId: string,
    turnId: string | null,
  ): boolean;
}

export function createConversationPlaybackAudioRuntime(options: {
  playbackTimelineRuntime: PlaybackTimelineRuntime<OutputSegmentMotionExecutionPayload>;
  audioSink: PlaybackTimelineAudioSink;
  speechOutputRuntime: SpeechOutputRuntime;
  live2dRuntime: Live2dRuntimePort;
  pmxLipSyncSink?: PlaybackTimelineLipSyncSink;
  getAvatarKind?: () => "live2d" | "pmx";
  sessionStore: TurnPlaybackSessionPort;
  presentation: ConversationPlaybackAudioPresentation;
  createLipSyncRuntime?: (
    callbacks: PlaybackTimelineLipSyncRuntimeCallbacks,
  ) => PlaybackTimelineLipSyncRuntime;
}): ConversationPlaybackAudioRuntime {
  const { playbackTimelineRuntime, presentation } = options;
  const live2dLipSyncSink = createLive2DLipSyncTimelineSink(options.live2dRuntime);
  const resolveLipSyncSink = (): PlaybackTimelineLipSyncSink =>
    options.getAvatarKind?.() === "pmx" && options.pmxLipSyncSink
      ? options.pmxLipSyncSink
      : live2dLipSyncSink;
  const activeLipSyncSink: PlaybackTimelineLipSyncSink = {
    attachAudio(audioOptions) {
      resolveLipSyncSink().attachAudio(audioOptions);
    },
    prepare() {
      return resolveLipSyncSink().prepare();
    },
    resume() {
      return resolveLipSyncSink().resume();
    },
    stop() {
      live2dLipSyncSink.stop();
      options.pmxLipSyncSink?.stop();
    },
  };
  let activeLipSyncRuntime: PlaybackTimelineLipSyncRuntime | null = null;

  function createLipSyncRuntime(
    callbacks: PlaybackTimelineLipSyncRuntimeCallbacks,
  ): PlaybackTimelineLipSyncRuntime {
    activeLipSyncRuntime?.stop();
    const runtime = options.createLipSyncRuntime
      ? options.createLipSyncRuntime(callbacks)
      : createPlaybackTimelineLipSyncRuntime(activeLipSyncSink, callbacks);
    activeLipSyncRuntime = runtime;
    return runtime;
  }

  function createLipSyncSink(
    turnId: string | null,
    messageId: string,
  ): PlaybackTimelineAudioLipSyncSink {
    return createPlaybackTimelineAudioLipSyncSink({
      turnId,
      messageId,
      pushHistory: (_role, text) => presentation.reportPlaybackHistory(text),
      createLipSyncRuntime,
      getAudioFeatures: (featureTurnId, featureMessageId, elapsedMs) =>
        options.sessionStore.getAudioFeatures(
          featureTurnId,
          featureMessageId,
          elapsedMs,
        ),
      markLipSyncTimelineStarted: playbackTimelineRuntime.markLipSyncTimelineStarted,
      markLipSyncTimelineTerminal: playbackTimelineRuntime.markLipSyncTimelineTerminal,
    });
  }

  const audioSegmentSink = createPlaybackTimelineAudioSegmentSink({
    audioSink: options.audioSink,
    startLipSyncTimelineSink: playbackTimelineRuntime.startLipSyncTimelineSink,
    createLipSyncSink,
  });
  const audioSegmentRunner = createPlaybackTimelineAudioSegmentRunner({
    runtime: playbackTimelineRuntime,
    audioSegmentSink,
  });
  const pcmPlayback = createPcmTimelinePlayback({
    runtime: playbackTimelineRuntime,
    speechOutput: options.speechOutputRuntime,
    waitForInitialAudioFeatures: (turnId, messageId, timeoutMs) =>
      options.sessionStore.waitForInitialAudioFeatures(
        turnId,
        messageId,
        timeoutMs,
      ),
    createLipSyncSink,
    onPreparing: () => presentation.reportAudioPlaybackPreparing(),
    onStarted: (turnId, durationMs) => presentation.reportAudioPlaybackStarted(turnId, durationMs),
    onEnded: (turnId, messageId) => presentation.reportAudioPlaybackEnded(turnId, messageId),
    onFailed: (reason, turnId, messageId) => presentation.reportAudioPlaybackFailed(reason, turnId, messageId),
  });

  async function startAudioSegmentPlayback(
    audioUrl: string,
    turnId: string | null,
    messageId: string,
  ): Promise<void> {
    reportLatencyStage("audio_prepare_start", turnId, null, messageId);
    presentation.reportAudioPlaybackPreparing();
    await audioSegmentRunner.start(audioUrl, turnId, messageId, {
      onPlaybackStarted: (event) => {
        reportLatencyStage("audio_prepare_end", turnId, null, messageId);
        reportLatencyStage("audio_started", turnId, null, messageId);
        presentation.reportAudioPlaybackStarted(turnId, event.durationMs);
      },
      onEnded: () => {
        reportLatencyStage("audio_ended", turnId, null, messageId);
        presentation.reportAudioPlaybackEnded(turnId, messageId);
      },
      onError: (reason) => {
        presentation.reportAudioPlaybackFailed(reason, turnId, messageId);
      },
    });
  }

  function releaseAudioForTimelinePlayback(
    audioUrl: string,
    messageId: string,
    turnId: string | null,
  ): boolean {
    if (!audioUrl.trim()) {
      return false;
    }
    if (pcmPlayback.isActive()) throw new Error("audio_timeline_pcm_stream_active");
    void startAudioSegmentPlayback(audioUrl, turnId, messageId);
    return true;
  }

  function stopAudioPlayback(
    turnId: string | null,
    messageId: string | null,
    reason: string,
  ): void {
    try {
      audioSegmentRunner.stop(turnId, messageId, reason);
    } finally {
      presentation.reportAudioPlaybackEnded(turnId, messageId ?? undefined);
    }
  }

  function findActiveAudioSegments(): PlaybackTimelineAudioSegmentIdentity[] {
    return playbackTimelineRuntime.findActiveAudioTimelineSegments();
  }

  function findOpenAudioSegments(): PlaybackTimelineAudioSegmentIdentity[] {
    return playbackTimelineRuntime.findOpenAudioTimelineSegments();
  }

  function findActiveAudioSegment(): PlaybackTimelineAudioSegmentIdentity | null {
    return findActiveAudioSegments()[0] ?? null;
  }

  function findOpenAudioSegment(): PlaybackTimelineAudioSegmentIdentity | null {
    return findOpenAudioSegments()[0] ?? null;
  }

  function findOpenExecutionSegment(): PlaybackTimelineAudioSegmentIdentity | null {
    return playbackTimelineRuntime.findOpenExecutionTimelineSegments()[0] ?? null;
  }

  function stopAudioAndSettleTurn(turnId: string | null, reason: string): void {
    const errors: unknown[] = [];
    let activeSegment: PlaybackTimelineAudioSegmentIdentity | null = null;
    try {
      activeSegment = findOpenAudioSegments().find((segment) => segment.turnId === turnId) ?? null;
    } catch (error) {
      console.error("[AudioSettlement] open audio lookup failed.", error);
      errors.push(error);
    }
    if (activeSegment) {
      try {
        stopAudioPlayback(activeSegment.turnId, activeSegment.messageId, reason);
      } catch (error) {
        console.error(`[AudioSettlement] audio stop (${activeSegment.messageId}) failed.`, error);
        errors.push(error);
      }
    }
    try {
      playbackTimelineRuntime.stopTimelinesForTurn(turnId, reason);
    } catch (error) {
      console.error("[AudioSettlement] turn timeline stop failed.", error);
      errors.push(error);
    }
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  function stopAudioAndSettleAll(reason: string): void {
    const errors: unknown[] = [];
    let activeSegments: PlaybackTimelineAudioSegmentIdentity[] = [];
    try {
      activeSegments = findOpenAudioSegments();
    } catch (error) {
      console.error("[AudioSettlement] open audio enumeration failed.", error);
      errors.push(error);
    }
    for (const segment of activeSegments) {
      try {
        stopAudioPlayback(segment.turnId, segment.messageId, reason);
      } catch (error) {
        console.error(`[AudioSettlement] audio stop (${segment.messageId}) failed.`, error);
        errors.push(error);
      }
    }
    try {
      playbackTimelineRuntime.stopAllTimelines(reason);
    } catch (error) {
      console.error("[AudioSettlement] all timeline stop failed.", error);
      errors.push(error);
    }
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  return {
    openPcmForTimelinePlayback: pcmPlayback.open,
    releaseAudioForTimelinePlayback,
    stopAudioAndSettleTurn,
    stopAudioAndSettleAll,
    findActiveAudioSegment,
    findOpenAudioSegment,
    findOpenExecutionSegment,
  };
}
