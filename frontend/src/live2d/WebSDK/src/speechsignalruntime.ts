import type {
  ExternalAudioSignalFrame,
  ExternalAudioSignalSourceOptions,
} from "../../../types/live2d-runtime";
export type {
  ExternalAudioSignalFrame,
  ExternalAudioSignalSourceOptions,
} from "../../../types/live2d-runtime";

export interface SpeechAudioFrame {
  sourceActive: boolean;
  voiced: boolean;
  posture: { phase: number; strength: number; remainingMs: number | null } | null;
  lipSyncActive: boolean;
  lipSyncIntensity: number;
  mouthRound: number;
  mouthWide: number;
}

const SPEECH_AUDIO_GAIN_MAX = 1.68;
const SPEECH_AUDIO_PITCH_GAIN_MAX = 1.25;
const SPEECH_BODY_GAIN_MAX = 1.18;
const LIP_SYNC_DIAGNOSTIC_FRAME_LIMIT = 2;

/** Samples Adapter-produced features on the existing Live2D update frame. */
export class SpeechSignalRuntime {
  private getSignalFrame?: () => ExternalAudioSignalFrame | null;
  private getRemainingMs?: () => number | null;
  public onSpeechPosture?: () => void;
  private activeSourceId: string | null = null;
  private currentFrame: ExternalAudioSignalFrame | null = null;
  private lipSyncEnabled = false;
  private lipSyncDiagnosticFrameCount = 0;
  private activeSourceFailureHandler: ((reason: string) => void) | null = null;
  private activeLipSyncUnavailableHandler: ((reason: string) => void) | null = null;

  public beginSource(
    sourceId: string,
    options: ExternalAudioSignalSourceOptions = {},
  ): void {
    const normalizedSourceId = normalizeSourceId(sourceId);
    if (this.activeSourceId !== null) {
      throw new Error(`speech_signal_source_already_active:${this.activeSourceId}`);
    }
    this.activeSourceId = normalizedSourceId;
    this.getSignalFrame = options.getSignalFrame;
    this.getRemainingMs = options.getRemainingMs;
    this.onSpeechPosture = options.onSpeechPosture;
    this.currentFrame = null;
    this.lipSyncEnabled = options.lipSyncEnabled !== false;
    this.lipSyncDiagnosticFrameCount = 0;
    this.activeSourceFailureHandler = typeof options.onFailed === "function"
      ? options.onFailed
      : null;
    this.activeLipSyncUnavailableHandler =
      typeof options.onLipSyncUnavailable === "function"
        ? options.onLipSyncUnavailable
        : null;
  }

  public endSource(sourceId: string): void {
    const normalizedSourceId = normalizeSourceId(sourceId);
    if (this.activeSourceId === null) {
      return;
    }
    if (this.activeSourceId !== normalizedSourceId) {
      throw new Error(
        `speech_signal_source_mismatch:${normalizedSourceId}:${this.activeSourceId}`,
      );
    }
    this.clearActiveSource();
  }

  public failActiveSource(reason: string): void {
    const normalizedReason = normalizeFailureReason(reason);
    if (this.activeSourceId === null) {
      return;
    }

    const failureHandler = this.activeSourceFailureHandler;
    this.clearActiveSource();
    if (!failureHandler) {
      return;
    }
    try {
      failureHandler(normalizedReason);
    } catch (error) {
      console.error("[SpeechSignalRuntime] source failure callback failed.", {
        reason: normalizedReason,
        error,
      });
    }
  }

  public disableLipSync(reason: string): void {
    const normalizedReason = normalizeFailureReason(reason);
    if (this.activeSourceId === null || !this.lipSyncEnabled) {
      return;
    }

    this.lipSyncEnabled = false;
    const unavailableHandler = this.activeLipSyncUnavailableHandler;
    this.activeLipSyncUnavailableHandler = null;
    try {
      unavailableHandler?.(normalizedReason);
    } catch (error) {
      console.error("[SpeechSignalRuntime] lip sync unavailable callback failed.", {
        reason: normalizedReason,
        error,
      });
    }
  }

  public reset(): void {
    this.clearActiveSource();
  }

  public advanceFrame(
    _deltaTimeSeconds: number,
    includeLipSync: boolean,
  ): SpeechAudioFrame {
    this.currentFrame = this.activeSourceId === null
      ? null
      : this.getSignalFrame?.() ?? null;
    const frame = this.currentFrame;
    const lipSyncActive = includeLipSync
      && this.activeSourceId !== null
      && this.lipSyncEnabled
      && frame !== null;
    return {
      sourceActive: this.activeSourceId !== null,
      voiced: frame?.voiced ?? false,
      posture: frame && frame.postureStrength > 0.01
        ? {
            phase: frame.posturePhase,
            strength: frame.postureStrength,
            remainingMs: this.getRemainingMs?.() ?? null,
          }
        : null,
      lipSyncActive,
      mouthRound: lipSyncActive ? frame.mouthRound : 0,
      mouthWide: lipSyncActive ? frame.mouthWide : 0,
      lipSyncIntensity: lipSyncActive ? frame.lipSyncIntensity : 0,
    };
  }

  public getSpeechAudioGain(axisId: string): number {
    const channelName = axisId.startsWith("voice_following.")
      ? axisId.slice("voice_following.".length).split("|")[0]
      : axisId;
    const frame = this.currentFrame;
    const rawGain = channelName.startsWith("body_")
      ? (frame?.speechBodyGain ?? 0) * SPEECH_BODY_GAIN_MAX
      : (frame?.speechHeadGain ?? 0) * SPEECH_AUDIO_GAIN_MAX;
    return channelName.includes("pitch")
      ? Math.min(SPEECH_AUDIO_PITCH_GAIN_MAX, rawGain)
      : rawGain;
  }

  public getLipSyncDiagnosticSourceId(lipSyncIntensity: number): string | null {
    if (
      this.activeSourceId === null
      || !Number.isFinite(lipSyncIntensity)
      || lipSyncIntensity <= 0
      || this.lipSyncDiagnosticFrameCount >= LIP_SYNC_DIAGNOSTIC_FRAME_LIMIT
    ) {
      return null;
    }
    return this.activeSourceId;
  }

  public markLipSyncDiagnosticFrameLogged(sourceId: string): void {
    this.requireActiveSource(sourceId);
    if (this.lipSyncDiagnosticFrameCount < LIP_SYNC_DIAGNOSTIC_FRAME_LIMIT) {
      this.lipSyncDiagnosticFrameCount += 1;
    }
  }

  private requireActiveSource(sourceId: string): void {
    const normalizedSourceId = normalizeSourceId(sourceId);
    if (this.activeSourceId !== normalizedSourceId) {
      throw new Error(
        `speech_signal_source_mismatch:${normalizedSourceId}:${this.activeSourceId ?? "none"}`,
      );
    }
  }

  private clearActiveSource(): void {
    this.activeSourceId = null;
    this.getSignalFrame = undefined;
    this.getRemainingMs = undefined;
    this.onSpeechPosture = undefined;
    this.currentFrame = null;
    this.activeSourceFailureHandler = null;
    this.activeLipSyncUnavailableHandler = null;
    this.lipSyncEnabled = false;
    this.lipSyncDiagnosticFrameCount = 0;
  }
}

function normalizeSourceId(sourceId: string): string {
  const normalized = typeof sourceId === "string" ? sourceId.trim() : "";
  if (!normalized) {
    throw new Error("speech_signal_source_id_missing");
  }
  return normalized;
}

function normalizeFailureReason(reason: string): string {
  const normalized = typeof reason === "string" ? reason.trim() : "";
  if (!normalized) {
    throw new Error("speech_signal_failure_reason_missing");
  }
  return normalized;
}
