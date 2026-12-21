import type {
  PlaybackTimelineLipSyncSink,
} from "../playback-timeline/lipSyncSink.js";
import type { OutputAudioFeatureFrame } from "../types/protocol.js";
import type { ExternalAudioSignalFrame } from "../types/live2d-runtime.d.ts";
import type { Live2dRuntimePort } from "./runtimePort.js";

interface LiveLipSyncRuntime {
  stop: () => void;
}

interface LiveLipSyncStartResult {
  runtime: LiveLipSyncRuntime | null;
  failureReason: string | null;
}

export function createLive2DLipSyncTimelineSink(
  runtime: Live2dRuntimePort,
): PlaybackTimelineLipSyncSink {
  let liveRuntime: LiveLipSyncRuntime | null = null;
  let attachmentSerial = 0;
  let markActiveStarted: (() => void) | null = null;
  let markActiveUnavailable: ((reason: string, degraded: boolean) => void) | null = null;

  function stop(): void {
    attachmentSerial += 1;
    liveRuntime?.stop();
    liveRuntime = null;
    markActiveStarted = null;
    markActiveUnavailable = null;
  }

  async function prepare(): Promise<void> {
    // Speech output activation is owned by the audio sink.
  }

  return {
    attachAudio(options) {
      stop();
      const serial = attachmentSerial;
      const sourceId = `speech-audio:${options.turnId ?? "preview"}:${options.messageId}:${serial}`;
      let started = false;
      let terminalUnavailable = false;
      const isActiveAttachment = () =>
        serial === attachmentSerial && options.isCurrentAudio();
      const markStarted = () => {
        if (!isActiveAttachment() || started || terminalUnavailable) {
          return;
        }
        started = true;
        options.onStarted();
      };
      const markUnavailable = (reason: string, degraded: boolean) => {
        if (!isActiveAttachment() || terminalUnavailable) {
          return;
        }
        if (!degraded) {
          terminalUnavailable = true;
        }
        options.onUnavailable(reason, degraded);
      };
      markActiveStarted = markStarted;
      markActiveUnavailable = markUnavailable;
      const result = startLiveLipSync(
        runtime,
        options.getAudioFeatureFrame,
        isActiveAttachment,
        sourceId,
        markUnavailable,
        options.getRemainingMs,
        options.onSpeechPosture,
      );
      liveRuntime = result.runtime;
      console.info("[Live2D] speech feature attachment evaluated.", {
        runtimeAvailable: result.runtime !== null,
        failureReason: result.failureReason,
      });
      if (result.failureReason) {
        markUnavailable(result.failureReason, result.runtime !== null);
      }
    },
    async resume() {
      await prepare();
      markActiveStarted?.();
    },
    prepare,
    stop,
  };
}

function startLiveLipSync(
  runtime: Live2dRuntimePort,
  getAudioFeatureFrame: () => OutputAudioFeatureFrame | null,
  isCurrentAudio: () => boolean,
  sourceId: string,
  onRuntimeFailure: (reason: string, degraded: boolean) => void,
  getRemainingMs?: () => number | null,
  onSpeechPosture?: () => void,
): LiveLipSyncStartResult {
  const beginAudioSignalSource = runtime.beginExternalAudioSignalSource.bind(runtime);
  const endAudioSignalSource = runtime.endExternalAudioSignalSource.bind(runtime);
  let sourceRuntime: LiveLipSyncRuntime | null = null;
  let sampleCount = 0;
  let missingFrameCount = 0;
  let voicedFrameCount = 0;
  let minLipSyncIntensity = Number.POSITIVE_INFINITY;
  let maxLipSyncIntensity = Number.NEGATIVE_INFINITY;
  let hasLipSyncParameters = false;
  try {
    hasLipSyncParameters = runtime.hasConfiguredLipSyncParameters();
  } catch (error) {
    return reportLipSyncFailure("lip_sync_model_unavailable", error);
  }

  try {
    beginAudioSignalSource(sourceId, {
      getSignalFrame: () => {
        if (!isCurrentAudio()) return null;
        const frame = getAudioFeatureFrame();
        if (!frame) {
          missingFrameCount += 1;
          return null;
        }
        sampleCount += 1;
        if (frame.voiced) voicedFrameCount += 1;
        minLipSyncIntensity = Math.min(minLipSyncIntensity, frame.lip_sync_intensity);
        maxLipSyncIntensity = Math.max(maxLipSyncIntensity, frame.lip_sync_intensity);
        return toSignalFrame(frame);
      },
      lipSyncEnabled: hasLipSyncParameters,
      getRemainingMs,
      onSpeechPosture,
      onFailed: (reason) => {
        sourceRuntime?.stop();
        onRuntimeFailure(reason, false);
      },
      onLipSyncUnavailable: (reason) => {
        onRuntimeFailure(reason, true);
      },
    });
  } catch (error) {
    return reportLipSyncFailure("speech_audio_signal_source_begin_failed", error);
  }

  let sourceEnded = false;
  const endSignalSource = () => {
    if (sourceEnded) {
      return;
    }
    sourceEnded = true;
    console.info("[Live2D] audio feature samples summarized.", {
      sourceId,
      sampleCount,
      missingFrameCount,
      voicedFrameCount,
      lipSyncMin: Number.isFinite(minLipSyncIntensity) ? minLipSyncIntensity : null,
      lipSyncMax: Number.isFinite(maxLipSyncIntensity) ? maxLipSyncIntensity : null,
    });
    try {
      endAudioSignalSource(sourceId);
    } catch (error) {
      console.error("[Live2D] audio signal source end failed.", {
        sourceId,
        error,
      });
    }
  };

  sourceRuntime = { stop: endSignalSource };
  return {
    runtime: sourceRuntime,
    failureReason: hasLipSyncParameters ? null : "lip_sync_parameters_unconfigured",
  };
}

function toSignalFrame(frame: OutputAudioFeatureFrame): ExternalAudioSignalFrame {
  return {
    voiced: frame.voiced,
    lipSyncIntensity: frame.lip_sync_intensity,
    mouthRound: frame.mouth_round,
    mouthWide: frame.mouth_wide,
    speechHeadGain: frame.speech_head_gain,
    speechBodyGain: frame.speech_body_gain,
    posturePhase: frame.posture_phase,
    postureStrength: frame.posture_strength,
  };
}

function reportLipSyncFailure(
  reason: string,
  error?: unknown,
): LiveLipSyncStartResult {
  console.error("[Live2D] lip sync failed.", { reason, error });
  return { runtime: null, failureReason: reason };
}
