import type { OutputAudioFeatureFrame } from "../types/protocol.js";
import type {
  PlaybackTimelineLipSyncAttachOptions,
  PlaybackTimelineLipSyncSink,
} from "../playback-timeline/lipSyncSink.js";
import type { PmxPresentationController } from "./pmxPresentationController.js";

export function createPmxLipSyncTimelineSink(
  controller: PmxPresentationController,
): PlaybackTimelineLipSyncSink {
  let activeOptions: PlaybackTimelineLipSyncAttachOptions | null = null;
  let attachmentSerial = 0;
  let runtimeAvailable = false;

  function stop(): void {
    attachmentSerial += 1;
    controller.setMouthSignalProvider(null);
    controller.setMouthSignal(null);
    activeOptions = null;
    runtimeAvailable = false;
  }

  return {
    attachAudio(options) {
      stop();
      const serial = attachmentSerial;
      activeOptions = options;
      runtimeAvailable = controller.hasRuntime();
      controller.setMouthSignalProvider(() => {
        if (
          serial !== attachmentSerial
          || activeOptions !== options
          || !options.isCurrentAudio()
        ) {
          return null;
        }
        return toPmxMouthSignal(options.getAudioFeatureFrame());
      });
      if (!runtimeAvailable) {
        options.onUnavailable("pmx_runtime_unavailable", true);
      }
    },
    async prepare() {},
    async resume() {
      activeOptions?.onStarted();
    },
    stop,
  };
}

function toPmxMouthSignal(
  frame: OutputAudioFeatureFrame | null,
) {
  if (!frame) return null;
  return {
    intensity: clamp(frame.lip_sync_intensity),
    mouthRound: clamp(frame.mouth_round),
    mouthWide: clamp(frame.mouth_wide),
  };
}

function clamp(value: number): number {
  return Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0));
}
