import type {
  AudioPlaybackClock,
  PlaybackTimelineClockReader,
  PlaybackTimelineSnapshot,
  TimelinePhase,
} from "./contracts.js";
import { reportLatencyStage } from "../adapter-connection/runtime/latency.js";
import {
  createPlaybackTimelineEngine,
  type PlaybackTimelineEngine,
} from "./playbackTimelineEngine.js";
import type {
  PlaybackTimelineSegmentExecutionPorts,
  PlaybackTimelineSegmentJob,
} from "./segmentJob.js";
import {
  executePlaybackTimelineSegmentJob,
  type PlaybackTimelineDeferredTextRelease,
  type PlaybackTimelineSegmentExecutorTimelinePort,
} from "./segmentJobExecutor.js";
import {
  createPlaybackTimelineSessionProjection,
  type PlaybackTimelineAudioSessionPort,
  type PlaybackTimelineMotionSessionPort,
  type PlaybackTimelineTerminal,
} from "./sessionProjection.js";
import {
  createSegmentIdentity,
  normalizeIdentityPart,
  segmentIdentityKey,
} from "../turn-playback/identity.js";
import { isSinkTerminal, SPEECH_MOTION_HANDOFF_FAILED } from "../turn-playback/terminals.js";

export type {
  PlaybackTimelineAudioSessionPort,
  PlaybackTimelineMotionSessionPort,
} from "./sessionProjection.js";

const AUDIO_TIMELINE_SINK_ID = "audio";
export const AUDIO_TIMELINE_START_TIMEOUT_MS = 3000;
const LIP_SYNC_TIMELINE_SINK_ID = "lip_sync";
const MAX_CLOSED_TIMELINE_KEYS = 512;
const MOTION_TIMELINE_SINK_ID = "motion";

type TimelineTerminal = PlaybackTimelineTerminal;
type PlaybackTimelineTerminalPhase = Extract<
  TimelinePhase,
  "completed" | "failed" | "interrupted"
>;

export type PlaybackTimelineSegmentLifecycleEvent =
  | {
    phase: "started";
    turnId: string | null;
    messageId: string;
    snapshot: PlaybackTimelineSnapshot | null;
    clockReader: PlaybackTimelineClockReader | null;
  }
  | {
    phase: "terminal";
    turnId: string | null;
    messageId: string;
    terminal: PlaybackTimelineTerminalPhase;
    reason?: string;
  };

interface PlaybackTimelineEntry {
  turnId: string | null;
  messageId: string;
  engine: PlaybackTimelineEngine;
  projectsMotionSession: boolean;
  motionHandoffRequested: boolean;
  deferredText: PlaybackTimelineDeferredTextRelease | null;
  audioStartTimeoutHandle: ReturnType<typeof globalThis.setTimeout> | null;
  audioInterruptHandler: ((reason: string) => void) | null;
}

interface PlaybackTimelineSinkStartOptions {
  scheduledWaitMs?: number;
  start?: () => boolean | void;
  onInterrupt?: (reason: string) => void;
  deferredText?: PlaybackTimelineDeferredTextRelease;
}

export interface PlaybackTimelineAudioSegment {
  turnId: string | null;
  messageId: string;
}

export interface PlaybackTimelineExecutionSegment {
  turnId: string | null;
  messageId: string;
}

export interface PlaybackTimelineRuntimeDeps<TMotionPayload = unknown> {
  segmentExecution: PlaybackTimelineSegmentExecutionPorts<TMotionPayload>;
  audioSession?: PlaybackTimelineAudioSessionPort;
  motionSession?: PlaybackTimelineMotionSessionPort;
  onAudioTimelineStarted?: (
    turnId: string | null,
    messageId: string,
    playbackTimeline: PlaybackTimelineSnapshot,
  ) => void;
  onAudioTimelineDurationReady?: (
    turnId: string | null,
    messageId: string,
    playbackTimeline: PlaybackTimelineSnapshot,
  ) => void;
}

export interface PlaybackTimelineRuntime<TMotionPayload = unknown> {
  handoffSpeechMotionTail: (turnId: string | null, messageId: string) => boolean;
  prepareActiveAudioMotion: (turnId: string | null, messageId: string) => void;
  startSegmentJob: (
    job: PlaybackTimelineSegmentJob<TMotionPayload>,
  ) => boolean;
  startIncrementalMotion: (options: {
    turnId: string | null;
    messageId: string;
    payload: TMotionPayload;
    source: string | null;
    receivedAtMs: number;
    lateByMs?: number | null;
    assistantText: string;
    speechCues: readonly import("../types/protocol.js").OutputSegmentSpeechCue[];
  }) => boolean;
  rejectMotionBeforeStart: (
    turnId: string | null,
    messageId: string,
    reason: string,
  ) => void;
  rejectAudioBeforeStart: (
    turnId: string | null,
    messageId: string,
    reason: string,
  ) => void;
  startAudioTimelineSink: (
    turnId: string | null,
    messageId: string,
    options: PlaybackTimelineSinkStartOptions,
  ) => boolean | void;
  setAudioTimelineInterruptHandler: (
    turnId: string | null,
    messageId: string,
    onInterrupt: (reason: string) => void,
  ) => void;
  startLipSyncTimelineSink: (
    turnId: string | null,
    messageId: string,
    start: () => boolean | void,
  ) => boolean | void;
  attachAudioTimelineClock: (
    turnId: string | null,
    messageId: string,
    audioClock: AudioPlaybackClock,
  ) => void;
  ensureMotionTimelineSinkForSegment: (
    turnId: string | null,
    messageId: string,
    onInterrupt?: (reason: string) => void,
  ) => boolean;
  markAudioTimelineDuration: (
    turnId: string | null,
    messageId: string,
    durationMs: number | null,
  ) => void;
  markAudioTimelineStarted: (
    turnId: string | null,
    messageId: string,
    startedAtMs: number,
    durationMs: number | null,
    audioClock: AudioPlaybackClock,
  ) => boolean;
  markLipSyncTimelineStarted: (
    turnId: string | null,
    messageId: string,
  ) => void;
  markLipSyncTimelineTerminal: (
    turnId: string | null,
    messageId: string,
    terminal: TimelineTerminal,
    reason: string,
  ) => void;
  markMotionTimelineStarted: (
    turnId: string | null,
    messageId: string,
  ) => void;
  markMotionTimelineTerminal: (
    turnId: string | null,
    messageId: string,
    terminal: TimelineTerminal,
    reason: string,
  ) => void;
  markAudioTimelineTerminal: (
    turnId: string | null,
    messageId: string,
    terminal: TimelineTerminal,
    reason: string,
  ) => void;
  stopTimelineForSegment: (
    turnId: string | null,
    messageId: string,
    reason: string,
  ) => void;
  stopTimelinesForTurn: (turnId: string | null, reason: string) => void;
  stopAllTimelines: (reason: string) => void;
  getTimelineSnapshotForSegment: (
    turnId: string | null,
    messageId: string,
  ) => PlaybackTimelineSnapshot | null;
  getTimelineClockReaderForSegment: (
    turnId: string | null,
    messageId: string,
  ) => PlaybackTimelineClockReader | null;
  subscribeExecutionStateChanges: (
    listener: () => void,
  ) => () => void;
  subscribeSegmentLifecycle: (
    listener: (event: PlaybackTimelineSegmentLifecycleEvent) => void,
  ) => () => void;
  findActiveAudioTimelineSegments: () => PlaybackTimelineAudioSegment[];
  findOpenAudioTimelineSegments: () => PlaybackTimelineAudioSegment[];
  findOpenExecutionTimelineSegments: () => PlaybackTimelineExecutionSegment[];
  findPlaybackReleaseBlockers: () => PlaybackTimelineExecutionSegment[];
}

export function createPlaybackTimelineRuntime<TMotionPayload = unknown>(
  deps: PlaybackTimelineRuntimeDeps<TMotionPayload>,
): PlaybackTimelineRuntime<TMotionPayload> {
  const timelines = new Map<string, PlaybackTimelineEntry>();
  const closedTimelineKeys = new Set<string>();
  const startedSegmentKeys = new Set<string>();
  const terminalSegmentKeys = new Set<string>();
  const executionStateListeners = new Set<() => void>();
  const segmentLifecycleListeners = new Set<
    (event: PlaybackTimelineSegmentLifecycleEvent) => void
  >();
  let executionStateNotificationPending = false;
  const sessionProjection = createPlaybackTimelineSessionProjection({
    audioSession: deps.audioSession,
    motionSession: deps.motionSession,
  });

  function runTimelineCleanupStep(
    step: string,
    action: () => void,
    errors: unknown[],
  ): void {
    try {
      action();
    } catch (error) {
      console.error(`[PlaybackTimelineRuntime] ${step} failed.`, error);
      errors.push(error);
    }
  }

  function notifyExecutionStateChanged(): void {
    if (executionStateNotificationPending) {
      return;
    }
    executionStateNotificationPending = true;
    queueMicrotask(() => {
      executionStateNotificationPending = false;
      for (const listener of executionStateListeners) {
        try {
          listener();
        } catch (error) {
          console.error(
            "[PlaybackTimelineRuntime] execution state listener failed.",
            error,
          );
        }
      }
    });
  }

  function notifySegmentStarted(
    turnId: string | null,
    messageId: string,
    snapshot: PlaybackTimelineSnapshot | null,
    clockReader: PlaybackTimelineClockReader | null,
  ): void {
    const key = resolveTimelineKey(turnId, messageId);
    if (startedSegmentKeys.has(key) || terminalSegmentKeys.has(key)) {
      return;
    }
    rememberBoundedKey(startedSegmentKeys, key);
    emitSegmentLifecycle({
      phase: "started",
      turnId,
      messageId,
      snapshot,
      clockReader,
    });
  }

  function notifySegmentTerminal(
    timeline: PlaybackTimelineEntry,
    reasonOverride?: string,
  ): void {
    const key = resolveTimelineKey(timeline.turnId, timeline.messageId);
    if (terminalSegmentKeys.has(key)) {
      return;
    }
    rememberBoundedKey(terminalSegmentKeys, key);
    const snapshot = timeline.engine.getSnapshot();
    const phase = snapshot?.phase;
    const terminal: PlaybackTimelineTerminalPhase =
      phase === "completed" || phase === "interrupted" || phase === "failed"
        ? phase
        : "failed";
    const sinkReason = snapshot?.sinks.find((sink) =>
      sink.terminal === "failed" || sink.terminal === "interrupted"
    )?.reason;
    emitSegmentLifecycle({
      phase: "terminal",
      turnId: timeline.turnId,
      messageId: timeline.messageId,
      terminal,
      ...(reasonOverride || sinkReason
        ? { reason: reasonOverride || sinkReason }
        : {}),
    });
  }

  function emitSegmentLifecycle(
    event: PlaybackTimelineSegmentLifecycleEvent,
  ): void {
    for (const listener of segmentLifecycleListeners) {
      try {
        listener(event);
      } catch (error) {
        console.error("[PlaybackTimelineRuntime] segment lifecycle observer failed.", {
          phase: event.phase,
          turnId: event.turnId,
          messageId: event.messageId,
          error,
        });
      }
    }
  }

  function resolveTimelineKey(
    turnId: string | null,
    messageId: string,
  ): string {
    const identity = createSegmentIdentity(turnId, messageId);
    if (!identity) {
      throw new Error("Playback timeline requires non-empty turnId and messageId.");
    }
    return segmentIdentityKey(identity);
  }

  function getTimeline(
    turnId: string | null,
    messageId: string,
  ): PlaybackTimelineEntry | null {
    return timelines.get(resolveTimelineKey(turnId, messageId)) ?? null;
  }

  function setTimeline(
    turnId: string | null,
    messageId: string,
    entry: PlaybackTimelineEntry,
  ): void {
    const key = resolveTimelineKey(turnId, messageId);
    closedTimelineKeys.delete(key);
    timelines.set(key, entry);
  }

  function prepareAudioTimeline(
    turnId: string | null,
    messageId: string,
    options: PlaybackTimelineSinkStartOptions = {},
  ): void {
    const existing = getTimeline(turnId, messageId);
    if (existing?.engine.hasSink(AUDIO_TIMELINE_SINK_ID)) {
      if (options.deferredText) {
        if (existing.deferredText) {
          throw new Error("Playback timeline subtitle release already registered.");
        }
        existing.deferredText = options.deferredText;
      }
      if (options.onInterrupt) {
        existing.audioInterruptHandler = options.onInterrupt;
      }
      existing.engine.registerSink({
        id: AUDIO_TIMELINE_SINK_ID,
        required: true,
        start: options.start,
      });
      if (!existing.engine.hasSink(LIP_SYNC_TIMELINE_SINK_ID)) {
        existing.engine.registerSink({
          id: LIP_SYNC_TIMELINE_SINK_ID,
          required: false,
        });
      }
      console.info("[PlaybackTimelineRuntime] audio timeline reused.", {
        turnId,
        messageId,
        timeline: existing.engine.getSnapshot(),
      });
      return;
    }
    const engine = createPlaybackTimelineEngine();
    const entry: PlaybackTimelineEntry = {
      turnId,
      messageId,
      engine,
      projectsMotionSession: false,
      motionHandoffRequested: false,
      deferredText: options.deferredText ?? null,
      audioStartTimeoutHandle: null,
      audioInterruptHandler: options.onInterrupt ?? null,
    };
    engine.load(
      { turnId, messageId },
      [
        {
          id: AUDIO_TIMELINE_SINK_ID,
          required: true,
          start: options.start,
          onInterrupt: (reason) => entry.audioInterruptHandler?.(reason),
        },
        { id: LIP_SYNC_TIMELINE_SINK_ID, required: false },
      ],
    );
    setTimeline(turnId, messageId, entry);
    console.info("[PlaybackTimelineRuntime] audio timeline created.", {
      turnId,
      messageId,
      timeline: engine.getSnapshot(),
    });
  }

  function ensureAudioSegmentTimeline(
    turnId: string | null,
    messageId: string,
    options: {
      hasMotion: boolean;
    },
  ): boolean {
    prepareAudioTimeline(turnId, messageId);
    const timeline = getTimeline(turnId, messageId);
    if (!timeline) {
      return false;
    }
    if (options.hasMotion) {
      timeline.projectsMotionSession = true;
      const ensured = ensureMotionTimelineSink(turnId, messageId);
      console.info("[PlaybackTimelineRuntime] audio segment timeline prepared for motion.", {
        turnId,
        messageId,
        ensured,
        timeline: timeline.engine.getSnapshot(),
      });
      return ensured;
    }
    console.info("[PlaybackTimelineRuntime] audio segment timeline prepared without motion.", {
      turnId,
      messageId,
      timeline: timeline.engine.getSnapshot(),
    });
    return true;
  }

  function startAudioTimelineSink(
    turnId: string | null,
    messageId: string,
    options: PlaybackTimelineSinkStartOptions,
  ): boolean | void {
    prepareAudioTimeline(turnId, messageId, options);
    const timeline = getTimeline(turnId, messageId);
    if (!timeline) {
      throw new Error("Playback timeline missing after audio sink preparation.");
    }
    armAudioStartTimeout(timeline, options.scheduledWaitMs);
    let accepted: boolean | void;
    try {
      accepted = startTimelineSink(
        turnId,
        messageId,
        AUDIO_TIMELINE_SINK_ID,
      );
    } catch (error) {
      clearAudioStartTimeout(timeline);
      throw error;
    }
    if (accepted === false) {
      clearAudioStartTimeout(timeline);
    }
    console.info("[PlaybackTimelineRuntime] audio sink start requested.", {
      turnId,
      messageId,
      accepted,
      timeline: timeline.engine.getSnapshot(),
    });
    return accepted;
  }

  function setAudioTimelineInterruptHandler(
    turnId: string | null,
    messageId: string,
    onInterrupt: (reason: string) => void,
  ): void {
    const timeline = getTimelineWithSink(
      "audio.interrupt_handler",
      AUDIO_TIMELINE_SINK_ID,
      turnId,
      messageId,
    );
    if (!timeline) {
      throw new Error("Playback timeline audio sink is missing before player start.");
    }
    timeline.audioInterruptHandler = onInterrupt;
  }

  function startLipSyncTimelineSink(
    turnId: string | null,
    messageId: string,
    start: () => boolean | void,
  ): boolean | void {
    const timeline = getTimeline(turnId, messageId);
    if (!timeline) {
      throw new Error("Playback timeline missing before starting sink: lip_sync");
    }
    timeline.engine.registerSink({
      id: LIP_SYNC_TIMELINE_SINK_ID,
      required: false,
      start,
    });
    return startTimelineSink(turnId, messageId, LIP_SYNC_TIMELINE_SINK_ID);
  }

  function startSegmentJob(
    job: PlaybackTimelineSegmentJob<TMotionPayload>,
  ): boolean {
    const blockers = findPlaybackReleaseBlockers().filter((blocker) => !(
      !job.audio.release
      && job.audio.noAudioConfirmed
      && job.motion.payload !== null
      && blocker.turnId === job.turnId
      && blocker.messageId === job.messageId
    ));
    if (blockers.length > 0) {
      console.debug("[PlaybackTimelineRuntime] segment release blocked.", {
        turnId: job.turnId,
        messageId: job.messageId,
        reason: job.reason,
        blockers,
      });
      return false;
    }
    console.info("[PlaybackTimelineRuntime] segment job started.", {
      turnId: job.turnId,
      messageId: job.messageId,
      reason: job.reason,
      textRelease: job.text.release,
      audioRelease: job.audio.release,
      audioNoAudioConfirmed: job.audio.noAudioConfirmed,
      motionPresent: job.motion.payload !== null,
    });
    executePlaybackTimelineSegmentJob({
      job,
      ports: deps.segmentExecution,
      timeline: segmentExecutorTimelinePort,
    });
    if (
      job.text.release
      && job.audio.noAudioConfirmed
      && !job.audio.release
      && job.motion.payload === null
    ) {
      notifySegmentStarted(job.turnId, job.messageId, null, null);
    }
    notifyExecutionStateChanged();
    return true;
  }

  function startIncrementalMotion(options: {
    turnId: string | null;
    messageId: string;
    payload: TMotionPayload;
    source: string | null;
    receivedAtMs: number;
    lateByMs?: number | null;
    assistantText: string;
    speechCues: readonly import("../types/protocol.js").OutputSegmentSpeechCue[];
  }): boolean {
    const interrupt = (reason: string) => deps.segmentExecution.motionSink.interrupt(
      options.turnId,
      options.messageId,
      reason,
    );
    const timeline = getTimeline(options.turnId, options.messageId);
    if (timeline) timeline.projectsMotionSession = true;
    const timelineSnapshot = timeline?.engine.getSnapshot() ?? null;
    console.info("[PlaybackTimelineRuntime] incremental motion start requested.", {
      turnId: options.turnId,
      messageId: options.messageId,
      queuedDelayMs: Math.max(0, performance.now() - options.receivedAtMs),
      lateByMs: options.lateByMs ?? null,
      audioCurrentTimeMs: timelineSnapshot?.currentTimeMs ?? null,
      audioDurationMs: timelineSnapshot?.durationMs ?? null,
    });
    const prepared = ensureMotionTimelineSink(
      options.turnId,
      options.messageId,
      {
        start: () => deps.segmentExecution.motionSink.start(options.payload, {
          turnId: options.turnId,
          messageId: options.messageId,
          assistantText: options.assistantText,
          speechCues: options.speechCues,
          motionSource: options.source,
          receivedAtMs: options.receivedAtMs,
          lateByMs: options.lateByMs ?? null,
          timelineMode: "audio",
        }),
        onInterrupt: interrupt,
      },
    );
    if (!prepared || !startTimelineSink(options.turnId, options.messageId, MOTION_TIMELINE_SINK_ID)) {
      rejectMotionBeforeStart(options.turnId, options.messageId, "incremental_motion_start_rejected");
      return false;
    }
    deps.segmentExecution.session.markMotionReleased(options.turnId, options.messageId);
    deps.segmentExecution.session.markPhase(options.turnId, "playing");
    notifyExecutionStateChanged();
    return true;
  }

  const segmentExecutorTimelinePort: PlaybackTimelineSegmentExecutorTimelinePort = {
    startAudioSink(turnId, messageId, start, deferredText) {
      return startAudioTimelineSink(turnId, messageId, { start, deferredText });
    },
    ensureAudioSegmentTimeline,
    clearAudioSinkIfIdle(turnId, messageId) {
      clearTimelineIfSinkIdle(
        turnId,
        messageId,
        AUDIO_TIMELINE_SINK_ID,
      );
    },
    ensureMotionOnlyTimeline(turnId, messageId, start, interrupt) {
      return ensureMotionOnlyTimeline(
        turnId,
        messageId,
        { start, onInterrupt: interrupt },
      ) !== null;
    },
    ensureMotionTimelineSink(turnId, messageId, start, interrupt) {
      return ensureMotionTimelineSink(
        turnId,
        messageId,
        { start, onInterrupt: interrupt },
      );
    },
    startMotionSink(turnId, messageId) {
      const accepted = startTimelineSink(
        turnId,
        messageId,
        MOTION_TIMELINE_SINK_ID,
      );
      const started = accepted !== false;
      console.info("[PlaybackTimelineRuntime] motion sink start requested.", {
        turnId,
        messageId,
        accepted,
        started,
        timeline: getTimelineSnapshotForSegment(turnId, messageId),
      });
      return started;
    },
    rejectMotionBeforeStart,
    rejectAudioBeforeStart,
  };

  function rejectAudioBeforeStart(
    turnId: string | null,
    messageId: string,
    reason: string,
  ): void {
    const key = resolveTimelineKey(turnId, messageId);
    if (!sessionProjection.claimAudioRejection(key)) {
      return;
    }
    const timeline = getTimeline(turnId, messageId);
    if (timeline?.engine.hasSink(AUDIO_TIMELINE_SINK_ID)) {
      const audioSink = timeline.engine.getSnapshot()?.sinks.find(
        (sink) => sink.id === AUDIO_TIMELINE_SINK_ID,
      );
      if (audioSink && !isTerminalSinkValue(audioSink.terminal)) {
        markAudioTimelineTerminal(turnId, messageId, "failed", reason);
      }
      return;
    }
    sessionProjection.markAudioTerminal(
      turnId,
      messageId,
      "failed",
      reason,
    );
  }

  function rejectMotionBeforeStart(
    turnId: string | null,
    messageId: string,
    reason: string,
  ): void {
    console.warn("[PlaybackTimelineRuntime] motion rejected before start.", {
      turnId,
      messageId,
      reason,
      timeline: getTimelineSnapshotForSegment(turnId, messageId),
    });
    const key = resolveTimelineKey(turnId, messageId);
    if (!sessionProjection.claimMotionRejection(key)) {
      return;
    }
    const errors: unknown[] = [];
    runTimelineCleanupStep(
      "motion owner rejection",
      () => deps.segmentExecution.motionSink.interrupt(turnId, messageId, reason),
      errors,
    );
    const timeline = getTimeline(turnId, messageId);
    if (timeline) {
      const motionSink = timeline.engine.getSnapshot()?.sinks.find(
        (sink) => sink.id === MOTION_TIMELINE_SINK_ID,
      );
      if (motionSink && !isTerminalSinkValue(motionSink.terminal)) {
        markMotionTimelineTerminal(turnId, messageId, "failed", reason);
      } else if (motionSink || !timeline.projectsMotionSession) {
        if (errors.length === 0) {
          return;
        }
      } else {
        sessionProjection.markMotionTerminal(
          turnId,
          messageId,
          "failed",
          reason,
        );
      }
    } else {
      sessionProjection.markMotionTerminal(
        turnId,
        messageId,
        "failed",
        reason,
      );
    }
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  function startTimelineSink(
    turnId: string | null,
    messageId: string,
    sinkId: string,
  ): boolean | void {
    const timeline = getTimeline(turnId, messageId);
    if (!timeline) {
      throw new Error(`Playback timeline missing before starting sink: ${sinkId}`);
    }
    return timeline.engine.startSink(sinkId);
  }

  function ensureMotionOnlyTimeline(
    turnId: string | null,
    messageId: string,
    options: PlaybackTimelineSinkStartOptions = {},
  ): PlaybackTimelineSnapshot | null {
    const existing = getTimeline(turnId, messageId);
    if (existing && !existing.engine.hasSink(AUDIO_TIMELINE_SINK_ID)) {
      existing.projectsMotionSession = true;
      const ensured = ensureMotionTimelineSink(turnId, messageId, options);
      console.info("[PlaybackTimelineRuntime] motion-only timeline reused.", {
        turnId,
        messageId,
        ensured,
        timeline: existing.engine.getSnapshot(),
      });
      return ensured ? existing.engine.getSnapshot() : null;
    }
    if (existing) {
      const snapshot = existing.engine.getSnapshot();
      const audio = snapshot?.sinks.find((sink) => sink.id === AUDIO_TIMELINE_SINK_ID);
      const motion = snapshot?.sinks.find((sink) => sink.id === MOTION_TIMELINE_SINK_ID);
      if (audio?.terminal !== "completed" || (motion && motion.terminal !== "idle")) return null;
      // The finished audio clock cannot time a new action. Replace only its
      // unstarted motion owner with a fresh synthetic clock; never replay audio.
      clearAudioStartTimeout(existing);
    }
    const engine = createPlaybackTimelineEngine();
    engine.load(
      { turnId, messageId },
      [
        {
          id: MOTION_TIMELINE_SINK_ID,
          required: true,
          start: options.start,
          onInterrupt: options.onInterrupt,
        },
      ],
    );
    setTimeline(turnId, messageId, {
      turnId,
      messageId,
      engine,
      projectsMotionSession: true,
      motionHandoffRequested: false,
      deferredText: null,
      audioStartTimeoutHandle: null,
      audioInterruptHandler: null,
    });
    const snapshot = engine.getSnapshot();
    console.info("[PlaybackTimelineRuntime] motion-only timeline created.", {
      turnId,
      messageId,
      timeline: snapshot,
    });
    return snapshot;
  }

  function markAudioTimelineDuration(
    turnId: string | null,
    messageId: string,
    durationMs: number | null,
  ): void {
    const timeline = getTimelineWithSink(
      "audio.duration",
      AUDIO_TIMELINE_SINK_ID,
      turnId,
      messageId,
      {
        durationMs,
      },
    );
    if (!timeline) {
      return;
    }
    timeline.engine.setExpectedDurationMs(durationMs);
    sessionProjection.markAudioDuration(
      turnId,
      messageId,
      durationMs,
    );
    if (
      typeof durationMs === "number"
      && Number.isFinite(durationMs)
      && durationMs > 0
    ) {
      const snapshot = timeline.engine.getSnapshot();
      if (!snapshot) {
        throw new Error("Playback timeline snapshot missing after audio duration update.");
      }
      console.info("[PlaybackTimelineRuntime] audio timeline duration ready.", {
        turnId,
        messageId,
        durationMs,
        timeline: snapshot,
      });
      deps.onAudioTimelineDurationReady?.(turnId, messageId, snapshot);
    }
  }

  function prepareActiveAudioMotion(turnId: string | null, messageId: string): void {
    const snapshot = getTimeline(turnId, messageId)?.engine.getSnapshot();
    if (!snapshot || snapshot.clockSource !== "audio"
      || (snapshot.phase !== "playing" && snapshot.phase !== "paused")
      || snapshot.durationMs === null || snapshot.currentTimeMs >= snapshot.durationMs) return;
    const motion = snapshot.sinks.find((sink) => sink.id === MOTION_TIMELINE_SINK_ID);
    if (motion && motion.terminal !== "idle") return;
    deps.onAudioTimelineDurationReady?.(turnId, messageId, snapshot);
  }

  function markAudioTimelineStarted(
    turnId: string | null,
    messageId: string,
    startedAtMs: number,
    durationMs: number | null,
    audioClock: AudioPlaybackClock,
  ): boolean {
    const timeline = getTimelineWithSink(
      "audio.started",
      AUDIO_TIMELINE_SINK_ID,
      turnId,
      messageId,
      {
        startedAtMs,
        durationMs,
      },
    );
    if (!timeline) {
      return false;
    }
    const engine = timeline.engine;
    clearAudioStartTimeout(timeline);
    engine.setExpectedDurationMs(durationMs);
    engine.attachAudioClock(audioClock);
    engine.markSinkStarted(AUDIO_TIMELINE_SINK_ID);
    if (engine.getPhase() === "ready") {
      engine.start(startedAtMs);
    }
    // PCM can start on the device before Vue's session watcher runs. Release
    // older speech owners before this segment can start SpeechOnly or motion,
    // so their ownership is handed off while ModelEngine still identifies them.
    for (const previous of [...timelines.values()]) {
      if (previous !== timeline && previous.turnId === turnId) {
        handoffSpeechMotionTail(previous.turnId, previous.messageId);
      }
    }
    sessionProjection.markAudioStarted(
      turnId,
      messageId,
      startedAtMs,
      durationMs,
    );
    if (!releaseDeferredText(timeline)) {
      failTimelineSegment(timeline, "subtitle_sink_release_failed");
      deps.segmentExecution.session.markSessionFailed(
        turnId,
        `subtitle_sink_release_failed:${messageId}`,
      );
      return false;
    }
    const snapshot = engine.getSnapshot();
    if (!snapshot) {
      throw new Error("Playback timeline snapshot missing after audio start.");
    }
    notifySegmentStarted(
      turnId,
      messageId,
      snapshot,
      getTimelineClockReaderForSegment(turnId, messageId),
    );
    console.info("[PlaybackTimelineRuntime] audio timeline marked started.", {
      turnId,
      messageId,
      startedAtMs,
      durationMs,
      timeline: snapshot,
    });
    deps.onAudioTimelineStarted?.(turnId, messageId, snapshot);
    return true;
  }

  function attachAudioTimelineClock(
    turnId: string | null,
    messageId: string,
    audioClock: AudioPlaybackClock,
  ): void {
    const timeline = getTimelineWithSink(
      "audio.clock_attached",
      AUDIO_TIMELINE_SINK_ID,
      turnId,
      messageId,
    );
    if (!timeline) {
      throw new Error(
        `Playback timeline missing while attaching audio clock: ${messageId}`,
      );
    }
    timeline.engine.attachAudioClock(audioClock);
    console.info("[PlaybackTimeline] audio clock attached before playback.", {
      turnId,
      messageId,
      timelineId: timeline.engine.getSnapshot()?.timelineId ?? null,
    });
  }

  function markLipSyncTimelineStarted(
    turnId: string | null,
    messageId: string,
  ): void {
    const timeline = getTimelineWithSink(
      "lip_sync.started",
      LIP_SYNC_TIMELINE_SINK_ID,
      turnId,
      messageId,
    );
    if (!timeline) {
      return;
    }
    timeline.engine.markSinkStarted(LIP_SYNC_TIMELINE_SINK_ID);
  }

  function markLipSyncTimelineTerminal(
    turnId: string | null,
    messageId: string,
    terminal: TimelineTerminal,
    reason: string,
  ): void {
    const timeline = getTimelineWithSink(
      "lip_sync.terminal",
      LIP_SYNC_TIMELINE_SINK_ID,
      turnId,
      messageId,
      {
        terminal,
        reason,
      },
    );
    if (!timeline) {
      return;
    }
    timeline.engine.markSinkTerminal(
      LIP_SYNC_TIMELINE_SINK_ID,
      terminal,
      reason,
    );
  }

  function ensureMotionTimelineSink(
    turnId: string | null,
    messageId: string,
    options: PlaybackTimelineSinkStartOptions = {},
  ): boolean {
    const timeline = getTimeline(turnId, messageId);
    if (!timeline) {
      return false;
    }
    const engine = timeline.engine;
    if (!engine.hasSink(MOTION_TIMELINE_SINK_ID)) {
      engine.registerSink({
        id: MOTION_TIMELINE_SINK_ID,
        required: true,
        requiredForStart: false,
        start: options.start,
        onInterrupt: options.onInterrupt,
      });
    } else if (options.start) {
      engine.registerSink({
        id: MOTION_TIMELINE_SINK_ID,
        required: true,
        requiredForStart: false,
        start: options.start,
        onInterrupt: options.onInterrupt,
      });
    }
    console.info("[PlaybackTimelineRuntime] motion sink ensured.", {
      turnId,
      messageId,
      hasStartCallback: typeof options.start === "function",
      timeline: engine.getSnapshot(),
    });
    return true;
  }

  function markMotionTimelineStarted(
    turnId: string | null,
    messageId: string,
  ): void {
    const timeline = getTimelineWithSink(
      "motion.started",
      MOTION_TIMELINE_SINK_ID,
      turnId,
      messageId,
    );
    if (!timeline) {
      return;
    }
    const engine = timeline.engine;
    reportLatencyStage("motion_started", turnId, null, messageId);
    const before = engine.getSnapshot();
    if (
      timeline.projectsMotionSession
      && hasOpenSink(timeline, MOTION_TIMELINE_SINK_ID)
    ) {
      sessionProjection.markMotionStarted(turnId, messageId);
    }
    engine.markSinkStarted(MOTION_TIMELINE_SINK_ID);
    if (engine.getPhase() === "ready") {
      engine.start();
    }
    if (engine.getPhase() === "playing") {
      notifySegmentStarted(
        turnId,
        messageId,
        engine.getSnapshot(),
        getTimelineClockReaderForSegment(turnId, messageId),
      );
    }
    console.info("[PlaybackTimelineRuntime] motion timeline marked started.", {
      turnId,
      messageId,
      before,
      after: engine.getSnapshot(),
    });
  }

  function markMotionTimelineTerminal(
    turnId: string | null,
    messageId: string,
    terminal: TimelineTerminal,
    reason: string,
  ): void {
    const timeline = getTimelineWithSink(
      "motion.terminal",
      MOTION_TIMELINE_SINK_ID,
      turnId,
      messageId,
      {
        terminal,
        reason,
      },
    );
    if (!timeline) {
      return;
    }
    const before = timeline.engine.getSnapshot();
    if (hasOpenSink(timeline, MOTION_TIMELINE_SINK_ID)) {
      reportLatencyStage(terminal === "completed" ? "motion_ended"
        : terminal === "failed" ? "motion_failed" : "motion_interrupted", turnId, null, messageId);
      markMotionSessionTerminal(turnId, messageId, terminal, reason);
    }
    timeline.engine.markSinkTerminal(
      MOTION_TIMELINE_SINK_ID,
      terminal,
      reason,
    );
    clearTimelineIfTerminal(turnId, messageId);
    console.info("[PlaybackTimelineRuntime] motion timeline terminal recorded.", {
      turnId,
      messageId,
      terminal,
      reason,
      before,
      after: timeline.engine.getSnapshot(),
    });
    notifyExecutionStateChanged();
  }

  function markAudioTimelineTerminal(
    turnId: string | null,
    messageId: string,
    terminal: TimelineTerminal,
    reason: string,
  ): void {
    const timeline = getTimelineWithSink(
      "audio.terminal",
      AUDIO_TIMELINE_SINK_ID,
      turnId,
      messageId,
      {
        terminal,
        reason,
      },
    );
    if (!timeline) {
      return;
    }
    failDeferredText(
      timeline,
      `subtitle_audio_${terminal}_before_start:${reason}`,
    );
    if (terminal === "failed") {
      failTimelineSegment(timeline, reason);
      return;
    }
    const engine = timeline.engine;
    if (hasOpenSink(timeline, AUDIO_TIMELINE_SINK_ID)) {
      markAudioSessionTerminal(turnId, messageId, terminal, reason);
    }
    if (terminal === "interrupted") {
      failOpenMotionAfterAudioFailure(timeline, reason);
      engine.interrupt(reason);
    } else {
      engine.detachAudioClock();
      engine.markSinkTerminal(AUDIO_TIMELINE_SINK_ID, terminal, reason);
    }
    clearTimelineIfTerminal(turnId, messageId);
    notifyExecutionStateChanged();
  }

  function stopTimelineForSegment(
    turnId: string | null,
    messageId: string,
    reason: string,
  ): void {
    const timeline = getTimeline(turnId, messageId);
    if (!timeline) {
      warnMissingTimeline("timeline.stop", turnId, messageId, {
        reason,
      });
      return;
    }
    const errors: unknown[] = [];
    const hasOpenAudio = hasOpenSink(timeline, AUDIO_TIMELINE_SINK_ID);
    const hasOpenMotion = hasOpenSink(timeline, MOTION_TIMELINE_SINK_ID);
    runTimelineCleanupStep(
      "deferred text interruption",
      () => failDeferredText(timeline, `subtitle_timeline_stopped:${reason}`),
      errors,
    );
    if (hasOpenAudio) {
      runTimelineCleanupStep(
        "audio session interruption",
        () => markAudioSessionTerminal(turnId, messageId, "interrupted", reason),
        errors,
      );
    }
    if (hasOpenMotion) {
      runTimelineCleanupStep(
        "motion session interruption",
        () => markMotionSessionTerminal(turnId, messageId, "interrupted", reason),
        errors,
      );
    }
    runTimelineCleanupStep(
      "engine interruption",
      () => timeline.engine.interrupt(reason),
      errors,
    );
    runTimelineCleanupStep(
      "timeline removal",
      () => clearTimeline(turnId, messageId),
      errors,
    );
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  function stopTimelinesForTurn(turnId: string | null, reason: string): void {
    const normalizedTurnId = normalizeTurnId(turnId);
    const errors: unknown[] = [];
    for (const timeline of Array.from(timelines.values())) {
      if (normalizeTurnId(timeline.turnId) !== normalizedTurnId) {
        continue;
      }
      runTimelineCleanupStep(
        `turn timeline stop (${timeline.messageId})`,
        () => stopTimelineForSegment(timeline.turnId, timeline.messageId, reason),
        errors,
      );
    }
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  function stopAllTimelines(reason: string): void {
    const errors: unknown[] = [];
    for (const timeline of Array.from(timelines.values())) {
      runTimelineCleanupStep(
        `timeline stop (${timeline.messageId})`,
        () => stopTimelineForSegment(timeline.turnId, timeline.messageId, reason),
        errors,
      );
    }
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  function getTimelineSnapshotForSegment(
    turnId: string | null,
    messageId: string,
  ): PlaybackTimelineSnapshot | null {
    return getTimeline(turnId, messageId)?.engine.getSnapshot() ?? null;
  }

  function getTimelineClockReaderForSegment(
    turnId: string | null,
    messageId: string,
  ): PlaybackTimelineClockReader | null {
    const entry = getTimeline(turnId, messageId);
    if (!entry) {
      return null;
    }
    return {
      getSnapshot: () => {
        if (getTimeline(turnId, messageId) !== entry) {
          return null;
        }
        return entry.engine.getSnapshot();
      },
    };
  }

  function subscribeExecutionStateChanges(
    listener: () => void,
  ): () => void {
    executionStateListeners.add(listener);
    return () => executionStateListeners.delete(listener);
  }

  function subscribeSegmentLifecycle(
    listener: (event: PlaybackTimelineSegmentLifecycleEvent) => void,
  ): () => void {
    segmentLifecycleListeners.add(listener);
    return () => segmentLifecycleListeners.delete(listener);
  }

  function findActiveAudioTimelineSegments(): PlaybackTimelineAudioSegment[] {
    return findAudioTimelineSegments((audioSink) => audioSink?.terminal === "started");
  }

  function findOpenAudioTimelineSegments(): PlaybackTimelineAudioSegment[] {
    return findAudioTimelineSegments((audioSink) =>
      audioSink?.terminal === "idle" || audioSink?.terminal === "started"
    );
  }

  function findOpenExecutionTimelineSegments(): PlaybackTimelineExecutionSegment[] {
    const segments: PlaybackTimelineExecutionSegment[] = [];
    for (const timeline of timelines.values()) {
      const snapshot = timeline.engine.getSnapshot();
      if (!snapshot || isTimelineTerminalPhase(timeline)) {
        continue;
      }
      if (!snapshot.sinks.some((sink) => sink.required && !isTerminalSinkValue(sink.terminal))) {
        continue;
      }
      segments.push({
        turnId: timeline.turnId,
        messageId: timeline.messageId,
      });
    }
    return segments;
  }

  function findPlaybackReleaseBlockers(): PlaybackTimelineExecutionSegment[] {
    const segments: PlaybackTimelineExecutionSegment[] = [];
    for (const timeline of timelines.values()) {
      const snapshot = timeline.engine.getSnapshot();
      if (!snapshot || isTimelineTerminalPhase(timeline)) {
        continue;
      }
      // Preserve ordered ownership. The orchestrator may explicitly hand off
      // a completed speech segment's motion tail before starting its successor.
      const blocksRelease = snapshot.sinks.some(
        (sink) => sink.required && !isTerminalSinkValue(sink.terminal)
          && !(timeline.motionHandoffRequested && sink.id === MOTION_TIMELINE_SINK_ID),
      );
      if (!blocksRelease) {
        continue;
      }
      segments.push({
        turnId: timeline.turnId,
        messageId: timeline.messageId,
      });
    }
    return segments;
  }

  function handoffSpeechMotionTail(turnId: string | null, messageId: string): boolean {
    const timeline = getTimeline(turnId, messageId);
    const snapshot = timeline?.engine.getSnapshot();
    if (!timeline || !snapshot
      || snapshot.sinks.find((sink) => sink.id === AUDIO_TIMELINE_SINK_ID)?.terminal !== "completed"
      || !hasOpenSink(timeline, MOTION_TIMELINE_SINK_ID)) return false;
    if (timeline.motionHandoffRequested) return true;
    const motion = snapshot.sinks.find((sink) => sink.id === MOTION_TIMELINE_SINK_ID);
    if (motion?.terminal !== "started") {
      rejectMotionBeforeStart(turnId, messageId, "deferred_motion_speech_window_ended");
      return false;
    }
    const motionSink = deps.segmentExecution.motionSink;
    try {
      if (!motionSink.handoff(turnId, messageId)) {
        throw new Error("motion_handoff_owner_missing");
      }
    } catch (error) {
      console.warn("[PlaybackTimelineRuntime] retiring previous speech motion after failed handoff.", {
        turnId, messageId, error,
      });
      try {
        motionSink.interrupt(turnId, messageId, SPEECH_MOTION_HANDOFF_FAILED);
      } catch (stopError) {
        console.error("[PlaybackTimelineRuntime] failed to stop previous speech motion.", { turnId, messageId, stopError });
      }
      // Interrupt may synchronously deliver the terminal callback and close this timeline.
      if (getTimeline(turnId, messageId) === timeline && hasOpenSink(timeline, MOTION_TIMELINE_SINK_ID)) {
        markMotionTimelineTerminal(turnId, messageId, "failed", SPEECH_MOTION_HANDOFF_FAILED);
      }
      return false;
    }
    // Unblock the successor while the previous run eases out. Completion still
    // waits for its real terminal; a replacement inherits presentation state.
    timeline.motionHandoffRequested = true;
    reportLatencyStage("motion_handoff", turnId, null, messageId);
    notifyExecutionStateChanged();
    return true;
  }

  function findAudioTimelineSegments(
    predicate: (
      audioSink: PlaybackTimelineSnapshot["sinks"][number] | undefined,
    ) => boolean,
  ): PlaybackTimelineAudioSegment[] {
    const segments: PlaybackTimelineAudioSegment[] = [];
    for (const timeline of timelines.values()) {
      const snapshot = timeline.engine.getSnapshot();
      if (!snapshot || isTimelineTerminalPhase(timeline)) {
        continue;
      }
      const audioSink = snapshot.sinks.find((sink) =>
        sink.id === AUDIO_TIMELINE_SINK_ID
      );
      if (predicate(audioSink)) {
        segments.push({
          turnId: timeline.turnId,
          messageId: timeline.messageId,
        });
      }
    }
    return segments;
  }

  function clearTimelineIfTerminal(
    turnId: string | null,
    messageId: string,
  ): void {
    const timeline = getTimeline(turnId, messageId);
    if (!timeline) {
      return;
    }
    if (isTimelineTerminalPhase(timeline)) {
      clearTimeline(turnId, messageId);
    }
  }

  function clearTimelineIfSinkIdle(
    turnId: string | null,
    messageId: string,
    sinkId: string,
  ): void {
    const timeline = getTimeline(turnId, messageId);
    if (!timeline) {
      return;
    }
    const sink = timeline.engine.getSnapshot()?.sinks.find((item) =>
      item.id === sinkId
    );
    if (sink?.terminal === "idle") {
      failDeferredText(timeline, "subtitle_audio_release_failed");
      clearTimeline(turnId, messageId);
    }
  }

  function releaseDeferredText(timeline: PlaybackTimelineEntry): boolean {
    const deferred = timeline.deferredText;
    if (!deferred) {
      return true;
    }
    timeline.deferredText = null;
    if (deferred.release()) {
      return true;
    }
    deferred.fail("subtitle_sink_release_failed");
    return false;
  }

  function failDeferredText(
    timeline: PlaybackTimelineEntry,
    reason: string,
  ): void {
    const deferred = timeline.deferredText;
    if (!deferred) {
      return;
    }
    timeline.deferredText = null;
    if (!deferred.fail(reason)) {
      deps.segmentExecution.session.markSessionFailed(
        timeline.turnId,
        `subtitle_failure_projection_failed:${timeline.messageId}`,
      );
    }
  }

  function getTimelineWithSink(
    event: string,
    sinkId: string,
    turnId: string | null,
    messageId: string,
    details: Record<string, unknown> = {},
  ): PlaybackTimelineEntry | null {
    const timeline = getTimeline(turnId, messageId);
    if (!timeline) {
      handleMissingTimelineEvent(event, sinkId, turnId, messageId, details);
      return null;
    }
    if (!timeline.engine.hasSink(sinkId)) {
      handleMissingSinkEvent(event, sinkId, turnId, messageId, details);
      return null;
    }
    return timeline;
  }

  function clearTimeline(
    turnId: string | null,
    messageId: string,
  ): void {
    const key = resolveTimelineKey(turnId, messageId);
    const timeline = timelines.get(key);
    if (timeline) {
      notifySegmentTerminal(timeline);
      clearAudioStartTimeout(timeline);
      timelines.delete(key);
    }
    rememberBoundedKey(closedTimelineKeys, key);
    notifyExecutionStateChanged();
  }

  function armAudioStartTimeout(timeline: PlaybackTimelineEntry, scheduledWaitMs = 0): void {
    if (!Number.isFinite(scheduledWaitMs) || scheduledWaitMs < 0) {
      throw new Error("audio_scheduled_wait_invalid");
    }
    clearAudioStartTimeout(timeline);
    const timeoutHandle = globalThis.setTimeout(() => {
      const activeTimeline = getTimeline(timeline.turnId, timeline.messageId);
      if (activeTimeline !== timeline || !hasOpenSink(timeline, AUDIO_TIMELINE_SINK_ID)) {
        return;
      }
      console.error("[PlaybackTimelineRuntime] audio did not reach playing before deadline.", {
        turnId: timeline.turnId,
        messageId: timeline.messageId,
        timeoutMs: AUDIO_TIMELINE_START_TIMEOUT_MS,
      });
      failDeferredText(timeline, "subtitle_audio_start_timeout");
      failTimelineSegment(timeline, "audio_start_timeout");
    }, AUDIO_TIMELINE_START_TIMEOUT_MS + scheduledWaitMs);
    // Node-based tests must not remain alive solely for a browser playback deadline.
    const nodeTimeoutHandle = timeoutHandle as unknown as { unref?: () => void };
    nodeTimeoutHandle.unref?.();
    timeline.audioStartTimeoutHandle = timeoutHandle;
  }

  function clearAudioStartTimeout(timeline: PlaybackTimelineEntry): void {
    if (timeline.audioStartTimeoutHandle === null) {
      return;
    }
    globalThis.clearTimeout(timeline.audioStartTimeoutHandle);
    timeline.audioStartTimeoutHandle = null;
  }

  function isTimelineTerminalPhase(timeline: PlaybackTimelineEntry): boolean {
    const phase = timeline.engine.getPhase();
    return phase === "completed" || phase === "failed" || phase === "interrupted";
  }

  function markAudioSessionTerminal(
    turnId: string | null,
    messageId: string,
    terminal: TimelineTerminal,
    reason: string,
  ): void {
    sessionProjection.markAudioTerminal(
      turnId,
      messageId,
      terminal,
      reason,
    );
  }

  function markMotionSessionTerminal(
    turnId: string | null,
    messageId: string,
    terminal: TimelineTerminal,
    reason: string,
  ): void {
    const timeline = getTimeline(turnId, messageId);
    if (timeline && !timeline.projectsMotionSession) {
      return;
    }
    sessionProjection.markMotionTerminal(turnId, messageId, terminal, reason);
  }

  function failOpenMotionAfterAudioFailure(
    timeline: PlaybackTimelineEntry,
    reason: string,
  ): boolean {
    if (!hasOpenSink(timeline, MOTION_TIMELINE_SINK_ID)) {
      return false;
    }
    markMotionSessionTerminal(
      timeline.turnId,
      timeline.messageId,
      "failed",
      reason,
    );
    return true;
  }

  function failTimelineSegment(
    timeline: PlaybackTimelineEntry,
    reason: string,
  ): void {
    const errors: unknown[] = [];
    const hasOpenAudio = hasOpenSink(timeline, AUDIO_TIMELINE_SINK_ID);
    const hasOpenMotion = hasOpenSink(timeline, MOTION_TIMELINE_SINK_ID);
    if (hasOpenAudio) {
      runTimelineCleanupStep(
        "audio session failure",
        () => markAudioSessionTerminal(
          timeline.turnId,
          timeline.messageId,
          "failed",
          reason,
        ),
        errors,
      );
    }
    if (hasOpenMotion) {
      runTimelineCleanupStep(
        "motion session failure",
        () => markMotionSessionTerminal(
          timeline.turnId,
          timeline.messageId,
          "failed",
          reason,
        ),
        errors,
      );
    }
    runTimelineCleanupStep(
      "engine failure",
      () => timeline.engine.fail(reason),
      errors,
    );
    runTimelineCleanupStep(
      "failed timeline removal",
      () => clearTimeline(timeline.turnId, timeline.messageId),
      errors,
    );
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  function hasOpenSink(
    timeline: PlaybackTimelineEntry,
    sinkId: string,
  ): boolean {
    const sink = timeline.engine.getSnapshot()?.sinks.find((item) =>
      item.id === sinkId
    );
    return Boolean(sink && !isTerminalSinkValue(sink.terminal));
  }

  function handleMissingTimelineEvent(
    event: string,
    sinkId: string,
    turnId: string | null,
    messageId: string,
    details: Record<string, unknown>,
  ): void {
    if (closedTimelineKeys.has(resolveTimelineKey(turnId, messageId))) {
      warnMissingTimeline(event, turnId, messageId, details);
      return;
    }
    reportMissingTimelineWiring(event, sinkId, turnId, messageId, details);
    markMissingRequiredSinkTerminal(event, sinkId, turnId, messageId);
  }

  function handleMissingSinkEvent(
    event: string,
    sinkId: string,
    turnId: string | null,
    messageId: string,
    details: Record<string, unknown>,
  ): void {
    reportMissingSinkWiring(event, sinkId, turnId, messageId, details);
    markMissingRequiredSinkTerminal(event, sinkId, turnId, messageId);
  }

  function markMissingRequiredSinkTerminal(
    event: string,
    sinkId: string,
    turnId: string | null,
    messageId: string,
  ): void {
    const reason = `playback_timeline_missing_${sinkId}_sink:${event}`;
    if (sinkId === AUDIO_TIMELINE_SINK_ID) {
      rejectAudioBeforeStart(turnId, messageId, reason);
      return;
    }
    if (sinkId === MOTION_TIMELINE_SINK_ID) {
      rejectMotionBeforeStart(turnId, messageId, reason);
    }
  }

  return {
    handoffSpeechMotionTail,
    prepareActiveAudioMotion,
    startSegmentJob,
    startIncrementalMotion,
    rejectAudioBeforeStart,
    rejectMotionBeforeStart,
    startAudioTimelineSink,
    setAudioTimelineInterruptHandler,
    startLipSyncTimelineSink,
    attachAudioTimelineClock,
    ensureMotionTimelineSinkForSegment: (turnId, messageId, onInterrupt) =>
      ensureMotionTimelineSink(turnId, messageId, { onInterrupt }),
    markAudioTimelineDuration,
    markAudioTimelineStarted,
    markLipSyncTimelineStarted,
    markLipSyncTimelineTerminal,
    markMotionTimelineStarted,
    markMotionTimelineTerminal,
    markAudioTimelineTerminal,
    stopTimelineForSegment,
    stopTimelinesForTurn,
    stopAllTimelines,
    getTimelineSnapshotForSegment,
    getTimelineClockReaderForSegment,
    subscribeExecutionStateChanges,
    subscribeSegmentLifecycle,
    findActiveAudioTimelineSegments,
    findOpenAudioTimelineSegments,
    findOpenExecutionTimelineSegments,
    findPlaybackReleaseBlockers,
  };
}

function rememberBoundedKey(keys: Set<string>, key: string): void {
  keys.delete(key);
  keys.add(key);
  while (keys.size > MAX_CLOSED_TIMELINE_KEYS) {
    const oldestKey = keys.values().next().value;
    if (typeof oldestKey !== "string") {
      break;
    }
    keys.delete(oldestKey);
  }
}

const normalizeTurnId = normalizeIdentityPart;
const isTerminalSinkValue = isSinkTerminal;

function warnMissingTimeline(
  event: string,
  turnId: string | null,
  messageId: string,
  details: Record<string, unknown> = {},
): void {
  console.warn(
    "[PlaybackTimelineRuntime] dropped timeline event for missing segment timeline.",
    {
      event,
      turnId,
      messageId,
      ...details,
    },
  );
}

function reportMissingTimelineWiring(
  event: string,
  sinkId: string,
  turnId: string | null,
  messageId: string,
  details: Record<string, unknown> = {},
): void {
  console.error(
    "[PlaybackTimelineRuntime] missing segment timeline for required lifecycle event.",
    {
      event,
      sinkId,
      turnId,
      messageId,
      ...details,
    },
  );
}

function reportMissingSinkWiring(
  event: string,
  sinkId: string,
  turnId: string | null,
  messageId: string,
  details: Record<string, unknown> = {},
): void {
  console.error(
    "[PlaybackTimelineRuntime] missing segment sink for lifecycle event.",
    {
      event,
      sinkId,
      turnId,
      messageId,
      ...details,
    },
  );
}
