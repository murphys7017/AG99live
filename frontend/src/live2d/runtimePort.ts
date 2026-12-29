import type {
  DirectParameterPlanInput,
  DirectParameterPlanClockReader,
  DirectParameterPlanStartOptions,
  DirectParameterPlanTerminalStatus,
  GazeTarget,
  InteractionGazeInput,
  InteractionSwayInput,
  ExternalAudioSignalSourceOptions,
  IdleParameterPlanTerminalCallback,
  MotionResourceLifecycleCallbacks,
} from "../types/live2d-runtime.d.ts";
import type { BodyMotionPlayer } from "../types/bodyMotionTrack.js";

export interface Live2dRuntimePort extends BodyMotionPlayer {
  applyRuntimeEffectsSettings(settings: {
    ambientMotionEnabled: boolean;
    physicsResponseScale: number;
    protectedPhysicsOutputParameterIds: string[];
  }): void;
  startDirectParameterPlan(
    plan: DirectParameterPlanInput,
    options?: DirectParameterPlanStartOptions,
  ): boolean;
  stopDirectParameterPlan(
    reason?: string,
    status?: DirectParameterPlanTerminalStatus,
  ): void;
  updateDirectParameterStream(runId: string, open: boolean, plan?: DirectParameterPlanInput, fromMs?: number): boolean;
  releaseActiveMotion(): boolean;
  getDirectParameterPlanError(): string;
  startIdleParameterPlan(
    plan: DirectParameterPlanInput,
    actionId?: string,
    source?: string | null,
    onTerminal?: IdleParameterPlanTerminalCallback,
    playbackClockReader?: DirectParameterPlanClockReader,
  ): boolean;
  releaseIdleParameterPlan(actionId?: string, reason?: string): void;
  startMotion(
    group: string,
    no: number,
    priority: number,
    callbacks?: MotionResourceLifecycleCallbacks,
  ): unknown;
  stopMotion(reason?: string): void;
  getMotionStartError(): string;
  startInteractionSway(input: InteractionSwayInput): boolean;
  stopInteractionSway(): void;
  startInteractionGaze(input: InteractionGazeInput): boolean;
  updateInteractionGaze(target: GazeTarget): boolean;
  stopInteractionGaze(): void;
  beginExternalAudioSignalSource(
    sourceId: string,
    options?: ExternalAudioSignalSourceOptions,
  ): void;
  endExternalAudioSignalSource(sourceId: string): void;
  hasConfiguredLipSyncParameters(): boolean;
}

type WindowAdapter = NonNullable<ReturnType<NonNullable<Window["getLAppAdapter"]>>>;

export function createWindowLive2dRuntimePort(
  getSpeechPostureBindings?: () => InteractionSwayInput["bindings"],
): Live2dRuntimePort {
  const getAdapter = (): WindowAdapter | null => window.getLAppAdapter?.() ?? null;

  return {
    applyRuntimeEffectsSettings(settings) {
      getAdapter()?.applyRuntimeEffectsSettings(settings);
    },
    startDirectParameterPlan(plan, options) {
      return getAdapter()?.startDirectParameterPlan?.(plan, options) ?? false;
    },
    stopDirectParameterPlan(reason, status) {
      getAdapter()?.stopDirectParameterPlan?.(reason, status);
    },
    updateDirectParameterStream(runId, open, plan, fromMs) {
      return getAdapter()?.updateDirectParameterStream?.(runId, open, plan, fromMs) ?? false;
    },
    releaseActiveMotion() {
      return getAdapter()?.releaseActiveMotion?.() ?? false;
    },
    getDirectParameterPlanError() {
      return getAdapter()?.getDirectParameterPlanError?.().trim() ?? "";
    },
    startIdleParameterPlan(plan, actionId, source, onTerminal, playbackClockReader) {
      return getAdapter()?.startIdleParameterPlan?.(
        plan,
        actionId,
        source,
        onTerminal,
        playbackClockReader,
      ) ?? false;
    },
    releaseIdleParameterPlan(actionId, reason) {
      getAdapter()?.releaseIdleParameterPlan?.(actionId, reason);
    },
    startBodyMotionTrack(track) {
      return getAdapter()?.startBodyMotionTrack(track) ?? false;
    },
    canStartBodyMotionTrack(track) {
      return getAdapter()?.canStartBodyMotionTrack(track) ?? false;
    },
    cancelBodyMotionTrack(trackId) {
      getAdapter()?.cancelBodyMotionTrack(trackId);
    },
    releaseBodyMotionTrack(trackId) {
      getAdapter()?.releaseBodyMotionTrack(trackId);
    },
    getBodyMotionTrackError() {
      return getAdapter()?.getBodyMotionTrackError?.().trim() ?? "";
    },
    startMotion(group, no, priority, callbacks) {
      return getAdapter()?.startMotion?.(group, no, priority, callbacks) ?? -1;
    },
    stopMotion(reason) {
      getAdapter()?.stopMotion?.(reason);
    },
    getMotionStartError() {
      return getAdapter()?.getMotionStartError?.().trim() ?? "";
    },
    startInteractionSway(input) {
      return getAdapter()?.startInteractionSway?.(input) ?? false;
    },
    stopInteractionSway() {
      getAdapter()?.stopInteractionSway?.();
    },
    startInteractionGaze(input) {
      return getAdapter()?.startInteractionGaze?.(input) ?? false;
    },
    updateInteractionGaze(target) {
      return getAdapter()?.updateInteractionGaze?.(target) ?? false;
    },
    stopInteractionGaze() {
      getAdapter()?.stopInteractionGaze?.();
    },
    beginExternalAudioSignalSource(sourceId, options) {
      getAdapter()?.beginExternalAudioSignalSource?.(sourceId, {
        ...options,
        postureBindings: options?.postureBindings ?? getSpeechPostureBindings?.(),
      });
    },
    endExternalAudioSignalSource(sourceId) {
      getAdapter()?.endExternalAudioSignalSource?.(sourceId);
    },
    hasConfiguredLipSyncParameters() {
      return getAdapter()?.hasConfiguredLipSyncParameters?.() === true;
    },
  };
}
