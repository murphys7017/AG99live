import {
  createAdapterConnection,
  type AdapterConnectionCompositionInstance,
  type AdapterConnectionInstance,
} from "../adapter-connection/useAdapterConnection.js";
import type { DesktopRuntimeSettingsAccess } from "../adapter-connection/features/desktopSettings.js";
import type { ModelSyncInstance } from "../adapter-connection/model-sync/useModelSync.js";
import { createBrowserAudioTimelineSink } from "../playback-timeline/audioSink.js";
import { createSpeechOutputRuntime } from "../playback-timeline/speechOutputRuntime.js";
import type { PlaybackTimelineSegmentMotionSink } from "../playback-timeline/segmentJob.js";
import type {
  MotionPayloadNormalizer,
  OutputSegmentMotionExecutionPayload,
} from "../types/motion.js";
import type { TurnPlaybackSessionPort } from "../turn-playback/sessionStorePort.js";
import type { Live2dRuntimePort } from "../live2d/runtimePort.js";
import type { AvatarKind } from "../avatar3d/selection.js";
import type { PmxPresentationController } from "../avatar3d/pmxPresentationController.js";
import { createPmxLipSyncTimelineSink } from "../avatar3d/pmxLipSyncTimelineSink.js";
import {
  createAppPlaybackTimelineRuntime,
  type configurePlaybackTimelineMotionRuntime,
  type PlaybackTimelineWiringPort,
} from "./playbackTimelineWiring.js";

type SessionStore = TurnPlaybackSessionPort;
type PlaybackTimelineMotionRuntime = ReturnType<
  typeof configurePlaybackTimelineMotionRuntime
>;

export interface ConversationPlaybackRuntime {
  adapter: AdapterConnectionInstance;
  playbackTimeline: PlaybackTimelineWiringPort;
  dispose: () => Promise<void>;
  bindMotionTimelineRuntime: (
    motionRuntime: PlaybackTimelineMotionRuntime,
  ) => void;
}

export function createConversationPlaybackRuntime(options: {
  sessionStore: SessionStore;
  modelSync: ModelSyncInstance;
  normalizeMotionPayload: MotionPayloadNormalizer;
  desktopRuntimeSettings: DesktopRuntimeSettingsAccess;
  live2dRuntime: Live2dRuntimePort;
  pmxPresentationController: PmxPresentationController;
  getAvatarKind: () => AvatarKind;
}): ConversationPlaybackRuntime {
  let motionRuntime: PlaybackTimelineMotionRuntime | null = null;
  function requireMotionRuntime(): PlaybackTimelineMotionRuntime {
    if (!motionRuntime) {
      throw new Error("ModelEngine motion runtime is not initialized.");
    }
    return motionRuntime;
  }
  const requiredMotionTimelineSink: PlaybackTimelineSegmentMotionSink<OutputSegmentMotionExecutionPayload> = {
    start(payload, context) {
      return requireMotionRuntime().motionTimelineSink.start(payload, context);
    },
    interrupt(turnId, messageId, reason) {
      requireMotionRuntime().motionTimelineSink.interrupt(turnId, messageId, reason);
    },
    handoff(turnId, messageId) {
      return requireMotionRuntime().motionTimelineSink.handoff(turnId, messageId);
    },
  };
  const speechOutputRuntime = createSpeechOutputRuntime();
  const adapter: AdapterConnectionCompositionInstance = createAdapterConnection({
    sessionStore: options.sessionStore,
    modelSync: options.modelSync,
    normalizeMotionPayload: options.normalizeMotionPayload,
    desktopRuntimeSettings: options.desktopRuntimeSettings,
  });
  const audioSink = createBrowserAudioTimelineSink({ speechOutputRuntime });
  const pmxLipSyncSink = createPmxLipSyncTimelineSink(
    options.pmxPresentationController,
  );
  const playbackComposition = createAppPlaybackTimelineRuntime({
    sessionStore: options.sessionStore,
    adapterPlayback: adapter.playback,
    motionSink: requiredMotionTimelineSink,
    audioSink,
    speechOutputRuntime,
    live2dRuntime: options.live2dRuntime,
    pmxLipSyncSink,
    getAvatarKind: options.getAvatarKind,
    onAudioTimelineStarted: (turnId, messageId, timeline) => {
      adapter.reportSegmentPresented(turnId, messageId, "speech");
      requireMotionRuntime().handleAudioTimelineStarted(turnId, messageId, timeline);
    },
    onAudioTimelineDurationReady: (turnId, messageId, timeline) => {
      requireMotionRuntime().handleAudioTimelineDurationReady(
        turnId,
        messageId,
        timeline,
      );
    },
  });
  adapter.bindPlaybackAudioControl(playbackComposition.audioControl);
  const playbackTimeline = playbackComposition.playbackTimeline;

  async function dispose(): Promise<void> {
    const errors: unknown[] = [];
    try {
      await adapter.dispose();
    } catch (error) {
      errors.push(error);
    }
    audioSink.dispose();
    try {
      await speechOutputRuntime.dispose();
    } catch (error) {
      errors.push(error);
    }
    motionRuntime = null;
    if (errors.length > 0) {
      throw errors[0];
    }
  }

  return {
    adapter,
    playbackTimeline,
    dispose,
    bindMotionTimelineRuntime(nextRuntime) {
      if (motionRuntime) {
        throw new Error("ModelEngine motion runtime may only be bound once.");
      }
      motionRuntime = nextRuntime;
    },
  };
}
