import { watch, type DeepReadonly } from "vue";
import type { TurnPlaybackSessionPort } from "./sessionStorePort.js";
import type { OutputSegmentMotionExecutionPayload } from "../types/motion.js";
import type { SemanticAxisProfile } from "../types/semantic-axis-profile.js";
import type { BodyMotionPlayer } from "../types/bodyMotionTrack.js";
import { parseBodyMotionTrack } from "../model-engine/bodyMotionTrack.js";
import { cloneJson } from "../utils/cloneJson.js";
import {
  canReleaseAudio,
  canReleaseMotion,
  isPlaybackSegmentResolved,
} from "./selectors.js";
import { isSegmentLocallySettled, type TurnPlaybackSegment } from "./session.js";
import { createSegmentIdentity, segmentIdentityKey } from "./identity.js";
import type {
  PlaybackTimelineRuntime,
  PlaybackTimelineSegmentLifecycleEvent,
} from "../playback-timeline/playbackTimelineRuntime.js";

type SessionStore = TurnPlaybackSessionPort;
const MAX_LATE_MOTION_TAIL_MS = 1800;

interface TurnPlaybackOrchestratorOptions {
  sessionStore: SessionStore;
  getArdyProfile: () => SemanticAxisProfile | null;
  bodyMotionPlayer: BodyMotionPlayer;
  timelineRuntime: Pick<
    PlaybackTimelineRuntime<OutputSegmentMotionExecutionPayload>,
    | "startSegmentJob"
    | "handoffSpeechMotionTail"
    | "startIncrementalMotion"
    | "rejectMotionBeforeStart"
    | "subscribeExecutionStateChanges"
    | "subscribeSegmentLifecycle"
    | "prepareActiveAudioMotion"
  >;
}

export function useTurnPlaybackOrchestrator(
  options: TurnPlaybackOrchestratorOptions,
) {
  let scheduling = false;
  let reschedule = false;
  let disposed = false;

  function scheduleReadySegments(): void {
    if (disposed) return;
    if (scheduling) {
      reschedule = true;
      return;
    }
    scheduling = true;
    try {
      releaseReadySegments();
    } finally {
      scheduling = false;
      if (reschedule) {
        reschedule = false;
        queueMicrotask(scheduleReadySegments);
      }
    }
  }

  function executionKey(segment: { turnId: string | null; messageId: string }): string {
    const identity = createSegmentIdentity(segment.turnId, segment.messageId);
    if (!identity) throw new Error("playback_segment_identity_missing");
    return segmentIdentityKey(identity);
  }

  function failArdyBody(
    turnId: string | null,
    messageId: string,
    reason: string,
  ): void {
    options.sessionStore.markArdyBodyFailed(turnId, messageId, reason);
  }

  function handleArdyBodyTimelineEvent(
    event: PlaybackTimelineSegmentLifecycleEvent,
  ): void {
    const segment = options.sessionStore.getSegment(event.turnId, event.messageId);
    if (!segment || segment.ardyBody?.state !== "present") return;
    const playback = segment.ardyBodyPlayback;
    const trackId = executionKey(event);
    if (event.phase === "terminal") {
      options.bodyMotionPlayer.releaseBodyMotionTrack(trackId);
      if (playback.state === "pending" || playback.state === "started") {
        if (event.terminal === "completed") {
          options.sessionStore.markArdyBodyCompleted(event.turnId, event.messageId);
        } else {
          failArdyBody(
            event.turnId,
            event.messageId,
            event.reason || `ardy_body_timeline_${event.terminal}`,
          );
        }
      }
      return;
    }
    if (playback.state !== "pending") return;
    const snapshot = event.snapshot;
    const profile = options.getArdyProfile();
    if (!snapshot || !event.clockReader || snapshot.clockSource !== "audio"
      || snapshot.phase !== "playing" || !profile) {
      failArdyBody(event.turnId, event.messageId, "ardy_body_audio_clock_unavailable");
      return;
    }
    const parsed = parseBodyMotionTrack(trackId, segment.ardyBody.track, profile);
    if (!parsed.ok) {
      failArdyBody(event.turnId, event.messageId, parsed.reason);
      return;
    }
    const timelineId = snapshot.timelineId;
    const playbackTrack = {
      ...parsed.track,
      playbackClockReader: {
        getElapsedMs() {
          const current = event.clockReader?.getSnapshot();
          if (!current || current.timelineId !== timelineId
            || current.clockSource !== "audio") return null;
          return current.currentTimeMs;
        },
      },
      onComplete() {
        options.sessionStore.markArdyBodyCompleted(event.turnId, event.messageId);
      },
    };
    const started = options.bodyMotionPlayer.startBodyMotionTrack(playbackTrack);
    if (!started) {
      failArdyBody(event.turnId, event.messageId, "ardy_body_player_start_rejected");
      return;
    }
    options.sessionStore.markArdyBodyStarted(event.turnId, event.messageId);
  }

  function releaseReadySegments(): void {
    const yieldedSpeechWindows = new Set<string>();
    for (const session of options.sessionStore.getSessions()) {
      if (session.interrupted || session.phase === "completed" || session.phase === "failed") continue;
      let laterAudioStarted = false;
      for (let index = session.segmentOrder.length - 2; index >= 0; index--) {
        const previous = session.segments.get(session.segmentOrder[index]!);
        const next = session.segments.get(session.segmentOrder[index + 1]!);
        laterAudioStarted ||= next?.audio.started === true;
        if (!previous || !next
          || previous.audio.terminal !== "completed" || !previous.text.delivered) continue;
        const successorReady = laterAudioStarted
          || (next.incremental
            ? next.audio.terminal === "absent" && next.text.delivered && next.motion.payload !== null
            : isPlaybackSegmentResolved(next) && (canReleaseAudio(next) || next.audio.released));
        if (!successorReady) continue;
        yieldedSpeechWindows.add(executionKey(previous));
        if (!previous.motion.released && !previous.motion.absent
          && !previous.motion.failed && !previous.motion.completed) {
          // A generated result is still acknowledged later, but can no longer
          // animate this completed speech window or hold up the following audio.
          options.timelineRuntime.rejectMotionBeforeStart(
            previous.turnId, previous.messageId, "deferred_motion_speech_window_ended",
          );
        }
        options.timelineRuntime.handoffSpeechMotionTail(previous.turnId, previous.messageId);
      }
    }
    const hasYieldedSpeechWindow = (segment: DeepReadonly<TurnPlaybackSegment>) =>
      yieldedSpeechWindows.has(executionKey(segment));
    // Motion follows segment order independently of text/PCM production.
    // An unfinished earlier action must not overwrite a later action on arrival.
    for (const session of options.sessionStore.getSessions()) {
      if (session.interrupted || session.phase === "completed" || session.phase === "failed") continue;
      for (const segmentId of session.segmentOrder) {
        const segment = session.segments.get(segmentId);
        if (!segment?.incremental) continue;
        if (hasYieldedSpeechWindow(segment)) continue;
        if (segment.motion.absent && segment.audio.started && segment.audio.terminal === "idle") {
          options.timelineRuntime.prepareActiveAudioMotion(segment.turnId, segment.messageId);
        }
        if (segment.motion.failed || segment.motion.completed || segment.motion.absent) continue;
        if (segment.motion.payload && !segment.motion.released
          && segment.audio.terminal === "failed") {
          options.timelineRuntime.rejectMotionBeforeStart(
            segment.turnId, segment.messageId,
            `audio_failed_before_motion_release:${segment.audio.reason || "audio_failed"}`,
          );
          continue;
        }
        if (segment.audio.started && segment.audio.terminal === "idle"
          && segment.motion.payload && !segment.motion.released
          && segment.motion.receivedAtMs !== null) {
          options.timelineRuntime.startIncrementalMotion({
            turnId: segment.turnId, messageId: segment.messageId,
            payload: cloneReleasedMotionPayload(segment.motion.payload),
            source: segment.motion.source, receivedAtMs: segment.motion.receivedAtMs,
            lateByMs: segment.motion.lateByMs,
            assistantText: segment.text.content ?? "", speechCues: segment.speech.cues,
          });
        }
        // Pending motion retains its place, but never blocks the PCM consumer.
        break;
      }
    }
    let segment: DeepReadonly<TurnPlaybackSegment> | null = null;
    for (const session of options.sessionStore.getSessions()) {
      if (session.interrupted || session.phase === "completed" || session.phase === "failed") {
        continue;
      }
      segment = session.segmentOrder.map((id) => session.segments.get(id))
        .find((candidate) => candidate && !isSegmentLocallySettled(candidate)
          && !hasYieldedSpeechWindow(candidate)) ?? null;
      if (segment) {
        break;
      }
      if (!session.backend.synthFinished) {
        console.debug("[TurnPlaybackOrchestrator] waiting for synth_finished before releasing segment.", {
          turnId: session.turnId,
          phase: session.phase,
        });
        return;
      }
    }
    // Text/PCM remain owned by the stream consumer. Once audio is absent or
    // complete, a valid action gets its own motion timeline without audio replay.
    if (segment?.incremental) {
      if (
        segment.motion.payload
        && !segment.motion.released
        && !segment.motion.failed
        && !segment.motion.completed
        && (segment.audio.terminal === "absent" || segment.audio.terminal === "completed")
        && segment.motion.receivedAtMs !== null
      ) {
        if (segment.motion.lateByMs !== null
          && segment.motion.lateByMs > MAX_LATE_MOTION_TAIL_MS) {
          options.timelineRuntime.rejectMotionBeforeStart(
            segment.turnId,
            segment.messageId,
            `motion_late_tail_expired:${Math.round(segment.motion.lateByMs)}ms`,
          );
        } else {
          options.timelineRuntime.startSegmentJob({
            turnId: segment.turnId,
            messageId: segment.messageId,
            reason: segment.audio.terminal === "completed"
              ? "incremental_motion_after_audio"
              : "incremental_motion_without_audio",
            text: { release: false, content: segment.text.content },
            audio: { release: false, url: null, noAudioConfirmed: true },
            motion: {
              payload: cloneReleasedMotionPayload(segment.motion.payload),
              source: segment.motion.source,
              receivedAtMs: segment.motion.receivedAtMs,
              lateByMs: segment.motion.lateByMs,
            },
            speech: { cues: segment.speech.cues },
          });
        }
      }
      return;
    }
    if (!segment || !isPlaybackSegmentResolved(segment)) {
      if (segment) {
        console.debug("[TurnPlaybackOrchestrator] candidate segment is not atomically resolved.", {
          turnId: segment.turnId,
          messageId: segment.messageId,
          text: {
            contentPresent: Boolean(segment.text.content),
            released: segment.text.released,
            delivered: segment.text.delivered,
          },
          audio: {
            urlPresent: Boolean(segment.audio.url),
            released: segment.audio.released,
            terminal: segment.audio.terminal,
          },
          motion: {
            payloadPresent: segment.motion.payload !== null,
            released: segment.motion.released,
            started: segment.motion.started,
            completed: segment.motion.completed,
            absent: segment.motion.absent,
            failed: segment.motion.failed,
          },
        });
      }
      return;
    }
    if (segment.ardyBody?.state === "present"
      && segment.ardyBodyPlayback.state === "pending") {
      if (!segment.audio.url) {
        failArdyBody(
          segment.turnId,
          segment.messageId,
          `ardy_body_audio_unavailable:${segment.audio.reason || segment.audio.terminal}`,
        );
        return;
      }
      const profile = options.getArdyProfile();
      if (!profile) {
        failArdyBody(segment.turnId, segment.messageId, "ardy_body_profile_unavailable");
        return;
      }
      const parsed = parseBodyMotionTrack(
        executionKey(segment),
        segment.ardyBody.track,
        profile,
      );
      if (!parsed.ok) {
        failArdyBody(segment.turnId, segment.messageId, parsed.reason);
        return;
      }
      if (!options.bodyMotionPlayer.canStartBodyMotionTrack(parsed.track)) {
        failArdyBody(segment.turnId, segment.messageId, "ardy_body_player_preflight_rejected");
        return;
      }
    }
    const session = options.sessionStore.getSession(segment.turnId);
    if (session?.phase === "collecting") {
      options.sessionStore.markPhase(segment.turnId, "ready");
    }

    if (
      segment.audio.terminal === "failed"
      && segment.motion.payload
      && !segment.motion.failed
      && !segment.motion.released
    ) {
      options.timelineRuntime.rejectMotionBeforeStart(
        segment.turnId,
        segment.messageId,
        `audio_failed_before_motion_release:${segment.audio.reason || "audio_failed"}`,
      );
    }

    const textOwnedByReleasedAudioTimeline = Boolean(segment.audio.url)
      && segment.audio.released
      && segment.audio.terminal === "idle";
    const releaseText = Boolean(segment.text.content)
      && !segment.text.released
      && !textOwnedByReleasedAudioTimeline;
    const releaseAudio = canReleaseAudio(segment);
    const releaseMotion = canReleaseMotion(segment)
      && segment.motion.payload !== null
      && segment.audio.terminal !== "failed";
    if (!releaseText && !releaseAudio && !releaseMotion) {
      console.debug("[TurnPlaybackOrchestrator] resolved segment has no newly releasable material.", {
        turnId: segment.turnId,
        messageId: segment.messageId,
        textReleased: segment.text.released,
        audioReleased: segment.audio.released,
        motionReleased: segment.motion.released,
      });
      return;
    }
    const motionPayload = releaseMotion && segment.motion.payload
      ? cloneReleasedMotionPayload(segment.motion.payload)
      : null;
    const receivedAtMs = releaseMotion ? segment.motion.receivedAtMs : null;
    const lateByMs = releaseMotion ? segment.motion.lateByMs : null;
    if (
      releaseMotion
      && (
        receivedAtMs === null
        || !Number.isFinite(receivedAtMs)
        || receivedAtMs < 0
      )
    ) {
      options.timelineRuntime.rejectMotionBeforeStart(
        segment.turnId,
        segment.messageId,
        "motion_received_at_missing",
      );
      return;
    }
    if (lateByMs !== null && lateByMs > MAX_LATE_MOTION_TAIL_MS) {
      options.timelineRuntime.rejectMotionBeforeStart(
        segment.turnId,
        segment.messageId,
        `motion_late_tail_expired:${Math.round(lateByMs)}ms`,
      );
      return;
    }
    const motionOnlyRelease = !releaseAudio
      && (segment.audio.terminal === "absent" || segment.audio.terminal === "completed");

    console.info("[TurnPlaybackOrchestrator] releasing atomic segment to playback timeline.", {
      turnId: segment.turnId,
      messageId: segment.messageId,
      releaseText,
      releaseAudio,
      releaseMotion,
      timelineMode: motionOnlyRelease
        ? "motion_only"
        : "audio",
      audioTerminal: segment.audio.terminal,
      motionPayloadKind: motionPayload?.kind ?? null,
    });
    options.timelineRuntime.startSegmentJob({
      turnId: segment.turnId,
      messageId: segment.messageId,
      reason: "atomic_output_segment_ready",
      text: {
        release: releaseText,
        content: segment.text.content,
      },
      audio: {
        release: releaseAudio,
        url: segment.audio.url,
        noAudioConfirmed: motionOnlyRelease,
      },
      motion: {
        payload: motionPayload,
        source: releaseMotion ? segment.motion.source : null,
        receivedAtMs,
        lateByMs,
      },
      speech: {
        cues: segment.speech.cues,
      },
    });
  }

  // Segments are committed atomically; only readiness and lifecycle replacements matter here.
  const unsubscribeSegmentLifecycle = options.timelineRuntime.subscribeSegmentLifecycle(
    handleArdyBodyTimelineEvent,
  );
  const stopSessionWatch = watch(
    () => options.sessionStore.getSessions().map((session) => ({
      id: session.id,
      phase: session.phase,
      ardyProfile: (() => {
        const profile = options.getArdyProfile();
        return profile
          ? `${profile.model_id}:${profile.profile_id}:${profile.revision}:${profile.source_hash}:${profile.status}`
          : null;
      })(),
      backendSynthFinished: session.backend.synthFinished,
      segments: session.segmentOrder.map((messageId) => {
        const segment = session.segments.get(messageId);
        return segment ? {
          messageId,
          textContent: segment.text.content,
          textReleased: segment.text.released,
          textDelivered: segment.text.delivered,
          audioUrl: segment.audio.url,
          audioReleased: segment.audio.released,
          audioStarted: segment.audio.started,
          audioTerminal: segment.audio.terminal,
          motionPending: segment.motion.pending,
          motionPayloadPresent: segment.motion.payload !== null,
          motionReleased: segment.motion.released,
          motionAbsent: segment.motion.absent,
          motionFailed: segment.motion.failed,
          motionCompleted: segment.motion.completed,
          ardyBodyPlayback: segment.ardyBodyPlayback.state,
          speechCueCount: segment.speech.cues.length,
        } : null;
      }),
    })),
    scheduleReadySegments,
    { immediate: true },
  );
  const unsubscribeExecutionStateChanges =
    options.timelineRuntime.subscribeExecutionStateChanges(scheduleReadySegments);

  return {
    flush: scheduleReadySegments,
    dispose() {
      disposed = true;
      stopSessionWatch();
      unsubscribeExecutionStateChanges();
      unsubscribeSegmentLifecycle();
    },
  };
}

function cloneReleasedMotionPayload(
  payload: DeepReadonly<OutputSegmentMotionExecutionPayload>,
): OutputSegmentMotionExecutionPayload {
  return cloneJson(payload) as unknown as OutputSegmentMotionExecutionPayload;
}
