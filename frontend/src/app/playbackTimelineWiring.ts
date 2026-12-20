import type { NormalizedMotionPayload } from "../types/motion.js";
import type { OutputSegmentSpeechCue } from "../types/protocol.js";
import type { AdapterPlaybackCompositionPort } from "../adapter-connection/useAdapterConnection.js";
import {
  createConversationPlaybackAudioRuntime,
  type ConversationPlaybackAudioRuntime,
} from "./conversationPlaybackAudioRuntime.js";
import type { MotionTimelinePreparationResult } from "../model-engine/runtime/playbackClock.js";
import type { PlaybackTimelineAudioSink } from "../playback-timeline/audioSink.js";
import type { SpeechOutputRuntime } from "../playback-timeline/speechOutputRuntime.js";
import type { PlaybackTimelineSnapshot } from "../playback-timeline/contracts.js";
import {
  createPlaybackTimelineRuntime,
  type PlaybackTimelineRuntime,
} from "../playback-timeline/playbackTimelineRuntime.js";
import type { PlaybackTimelineSegmentMotionSink } from "../playback-timeline/segmentJob.js";
import type { PlaybackTimelineMotionSink } from "../playback-timeline/motionTypes.js";
import type { TurnPlaybackSessionPort } from "../turn-playback/sessionStorePort.js";
import type { Live2dRuntimePort } from "../live2d/runtimePort.js";
import {
  createModelEngineMotionTimelineSink,
  createMotionTimelineRunTracker,
  projectMotionPlaybackClock,
  projectMotionPlaybackClockReader,
  type MotionTimelineRunTracker,
} from "../playback-integrations/modelEngineMotionSink.js";

export type PlaybackTimelineWiringPort = PlaybackTimelineRuntime<NormalizedMotionPayload>;
export interface PlaybackTimelineComposition {
  playbackTimeline: PlaybackTimelineWiringPort;
  audioControl: ConversationPlaybackAudioRuntime;
}
export interface PlaybackTimelineMotionEnginePort {
  releaseThinkingSway(turnId: string): void;
  ingestNormalizedPayload: PlaybackTimelineMotionSink["start"];
  interruptPlaybackSegment(turnId: string | null, messageId: string, reason: string): void;
  handoffPlaybackSegment(turnId: string | null, messageId: string): boolean;
  preparePlaybackTimeline(
    playbackTimeline: ReturnType<typeof projectMotionPlaybackClock>,
    assistantText: string,
    speechCues: readonly OutputSegmentSpeechCue[],
  ): MotionTimelinePreparationResult;
  handlePlaybackTimelineStarted(
    playbackTimeline: ReturnType<typeof projectMotionPlaybackClock>,
    playbackClockReader: ReturnType<typeof projectMotionPlaybackClockReader>,
    assistantText: string,
    speechCues: readonly OutputSegmentSpeechCue[],
  ): boolean | void;
}

type SessionStore = TurnPlaybackSessionPort;

export function createAppPlaybackTimelineRuntime(options: {
  sessionStore: SessionStore;
  adapterPlayback: AdapterPlaybackCompositionPort;
  motionSink: Pick<
    PlaybackTimelineSegmentMotionSink<NormalizedMotionPayload>,
    "start" | "interrupt" | "handoff"
  >;
  audioSink: PlaybackTimelineAudioSink;
  speechOutputRuntime: SpeechOutputRuntime;
  live2dRuntime: Live2dRuntimePort;
  onAudioTimelineStarted: (
    turnId: string | null,
    messageId: string,
    playbackTimeline: PlaybackTimelineSnapshot,
  ) => void;
  onAudioTimelineDurationReady: (
    turnId: string | null,
    messageId: string,
    playbackTimeline: PlaybackTimelineSnapshot,
  ) => void;
}): PlaybackTimelineComposition {
  const { sessionStore, adapterPlayback } = options;
  let audioRuntime: ConversationPlaybackAudioRuntime | null = null;
  const runtime = createPlaybackTimelineRuntime<NormalizedMotionPayload>({
    segmentExecution: {
      session: {
        markSessionFailed: sessionStore.markSessionFailed,
        markAudioReleased: sessionStore.markAudioReleased,
        markMotionReleased: sessionStore.markMotionReleased,
        markPhase: sessionStore.markPhase,
      },
      textSink: {
        releaseAssistantTextForPlayback:
          adapterPlayback.releaseAssistantTextForPlayback,
        failAssistantTextForPlayback:
          adapterPlayback.failAssistantTextForPlayback,
      },
      audioSink: {
        releaseAudioForPlayback(audioUrl, messageId, turnId) {
          if (!audioRuntime) {
            throw new Error("Conversation audio runtime is not initialized.");
          }
          return audioRuntime.releaseAudioForTimelinePlayback(audioUrl, messageId, turnId);
        },
      },
      motionSink: options.motionSink,
    },
    audioSession: {
      markAudioStarted: sessionStore.markAudioStarted,
      markAudioDuration: sessionStore.markAudioDuration,
      markAudioTerminal: sessionStore.markAudioTerminal,
    },
    motionSession: {
      markMotionStarted: sessionStore.markMotionStarted,
      markMotionCompleted: sessionStore.markMotionCompleted,
      markMotionFailed: sessionStore.markMotionFailed,
    },
    onAudioTimelineStarted: options.onAudioTimelineStarted,
    onAudioTimelineDurationReady: options.onAudioTimelineDurationReady,
  });

  audioRuntime = createConversationPlaybackAudioRuntime({
    playbackTimelineRuntime: runtime,
    audioSink: options.audioSink,
    speechOutputRuntime: options.speechOutputRuntime,
    live2dRuntime: options.live2dRuntime,
    sessionStore,
    presentation: {
      reportAudioPlaybackPreparing: adapterPlayback.reportAudioPlaybackPreparing,
      reportAudioPlaybackStarted: adapterPlayback.reportAudioPlaybackStarted,
      reportAudioPlaybackEnded: adapterPlayback.reportAudioPlaybackEnded,
      reportAudioPlaybackFailed: adapterPlayback.reportAudioPlaybackFailed,
      reportPlaybackHistory: adapterPlayback.reportPlaybackHistory,
    },
  });

  return {
    playbackTimeline: runtime,
    audioControl: audioRuntime,
  };
}

export function createPlaybackTimelineMotionRunTracker(
  playbackTimeline: PlaybackTimelineWiringPort,
): MotionTimelineRunTracker {
  return createMotionTimelineRunTracker({
    markMotionTimelineStarted: playbackTimeline.markMotionTimelineStarted,
    markMotionTimelineTerminal: playbackTimeline.markMotionTimelineTerminal,
  });
}

export function configurePlaybackTimelineMotionRuntime(options: {
  playbackTimeline: PlaybackTimelineWiringPort;
  motionEngine: PlaybackTimelineMotionEnginePort;
  onMissingPlaybackTimeline?: (
    turnId: string,
    messageId: string,
  ) => void;
  getCanonicalAssistantText: (
    turnId: string | null,
    messageId: string,
  ) => string;
  getCanonicalSpeechCues: (
    turnId: string | null,
    messageId: string,
  ) => readonly OutputSegmentSpeechCue[];
  onMotionPreparationNotApplicable?: (event: {
    turnId: string | null;
    messageId: string;
    timelineId: string;
    reason: string;
  }) => void;
}): {
  motionTimelineSink: PlaybackTimelineMotionSink;
  handleAudioTimelineStarted: (
    turnId: string | null,
    messageId: string,
    playbackTimeline: PlaybackTimelineSnapshot,
  ) => void;
  handleAudioTimelineDurationReady: (
    turnId: string | null,
    messageId: string,
    playbackTimeline: PlaybackTimelineSnapshot,
  ) => void;
} {
  const {
    playbackTimeline,
    motionEngine,
    onMissingPlaybackTimeline,
    getCanonicalAssistantText,
    getCanonicalSpeechCues,
    onMotionPreparationNotApplicable,
  } = options;

  function handleAudioTimelineStarted(
    turnId: string | null,
    messageId: string,
    preparedTimeline: PlaybackTimelineSnapshot,
  ): void {
    const normalizedTurnId = turnId?.trim() ?? "";
    const normalizedMessageId = messageId.trim();
    if (!normalizedTurnId || !normalizedMessageId) {
      throw new Error("Audio-backed motion requires turnId and messageId.");
    }
    const currentTimeline = playbackTimeline.getTimelineSnapshotForSegment(
      normalizedTurnId,
      normalizedMessageId,
    );
    if (!currentTimeline || currentTimeline.timelineId !== preparedTimeline.timelineId) {
      onMissingPlaybackTimeline?.(normalizedTurnId, normalizedMessageId);
      return;
    }
    motionEngine.releaseThinkingSway(normalizedTurnId);
    const motionSink = currentTimeline.sinks.find((sink) => sink.id === "motion");
    if (!motionSink) {
      // Short PCM can finish production before its first sample is presented;
      // duration-ready and started may therefore arrive in either order.
      if (currentTimeline.durationMs !== null) {
        handleAudioTimelineDurationReady(normalizedTurnId, normalizedMessageId, currentTimeline);
      }
      return;
    }
    if (motionSink.terminal !== "idle") {
      console.info("[PlaybackTimelineWiring] audio timeline started without pending motion sink.", {
        turnId: normalizedTurnId,
        messageId: normalizedMessageId,
        timeline: currentTimeline,
      });
      return;
    }
    if (currentTimeline.clockSource === "audio" && currentTimeline.durationMs !== null
      && currentTimeline.currentTimeMs >= currentTimeline.durationMs) {
      playbackTimeline.rejectMotionBeforeStart(
        normalizedTurnId, normalizedMessageId, "audio_window_ended_before_motion_start",
      );
      return;
    }
    const timelineClockReader = playbackTimeline.getTimelineClockReaderForSegment(
      normalizedTurnId,
      normalizedMessageId,
    );
    if (!timelineClockReader) {
      throw new Error("Audio-backed motion requires its segment Timeline clock reader.");
    }
    const started = motionEngine.handlePlaybackTimelineStarted(
      projectMotionPlaybackClock(currentTimeline),
      projectMotionPlaybackClockReader(timelineClockReader),
      getCanonicalAssistantText(normalizedTurnId, normalizedMessageId),
      getCanonicalSpeechCues(normalizedTurnId, normalizedMessageId),
    );
    console.info("[PlaybackTimelineWiring] audio timeline start forwarded to motion engine.", {
      turnId: normalizedTurnId,
      messageId: normalizedMessageId,
      started,
      timeline: currentTimeline,
    });
  }

  function handleAudioTimelineDurationReady(
    turnId: string | null,
    messageId: string,
    preparedTimeline: PlaybackTimelineSnapshot,
  ): void {
    const currentTimeline = playbackTimeline.getTimelineSnapshotForSegment(turnId, messageId);
    if (!currentTimeline || currentTimeline.timelineId !== preparedTimeline.timelineId) return;
    const motion = currentTimeline.sinks.find((sink) => sink.id === "motion");
    if (motion && motion.terminal !== "idle") return;
    console.info("[ModelEngine] audio timeline duration ready for motion preparation.", {
      turnId,
      messageId,
      timelineId: preparedTimeline.timelineId,
      phase: preparedTimeline.phase,
      clockSource: preparedTimeline.clockSource,
      durationMs: preparedTimeline.durationMs,
      sinks: preparedTimeline.sinks,
    });
    const result = motionEngine.preparePlaybackTimeline(
      projectMotionPlaybackClock(currentTimeline),
      getCanonicalAssistantText(turnId, messageId),
      getCanonicalSpeechCues(turnId, messageId),
    );
    if (result.status === "not_applicable") {
      onMotionPreparationNotApplicable?.({
        turnId,
        messageId,
        timelineId: preparedTimeline.timelineId,
        reason: result.reason,
      });
      return;
    }
    if (result.status === "failed") {
      console.error("[ModelEngine] motion preparation failed.", {
        turnId,
        messageId,
        source: result.source ?? "unknown",
        reason: result.reason,
      });
      return;
    }
    const registered = playbackTimeline.ensureMotionTimelineSinkForSegment(
      turnId,
      messageId,
      (reason) => motionEngine.interruptPlaybackSegment(
        turnId,
        messageId,
        reason,
      ),
    );
    if (!registered) {
      throw new Error("Prepared motion could not register its timeline sink.");
    }
    console.info("[PlaybackTimelineWiring] motion preparation registered with timeline.", {
      turnId,
      messageId,
      timelineId: preparedTimeline.timelineId,
      source: result.source,
      durationMs: preparedTimeline.durationMs,
    });
    const readyTimeline = playbackTimeline.getTimelineSnapshotForSegment(turnId, messageId);
    if (readyTimeline?.clockSource === "audio"
      && (readyTimeline.phase === "playing" || readyTimeline.phase === "paused")) {
      handleAudioTimelineStarted(turnId, messageId, readyTimeline);
    }
  }

  const motionTimelineSink = createModelEngineMotionTimelineSink({
    motionEngine,
    getPlaybackTimelineSnapshotForSegment: playbackTimeline.getTimelineSnapshotForSegment,
    getPlaybackTimelineClockReaderForSegment:
      playbackTimeline.getTimelineClockReaderForSegment,
    markMotionTimelineTerminal: playbackTimeline.markMotionTimelineTerminal,
  });

  return {
    motionTimelineSink,
    handleAudioTimelineStarted,
    handleAudioTimelineDurationReady,
  };
}
