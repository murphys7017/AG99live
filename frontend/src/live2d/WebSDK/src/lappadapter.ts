import { LAppLive2DManager } from "./lapplive2dmanager";
import { LAppModel } from "./lappmodel";
import type { BodyMotionPlaybackTrack, BodyMotionPlayer } from "../../../types/bodyMotionTrack";
import * as LAppDefine from './lappdefine';

import {
  CubismMotionQueueEntryHandle,
  InvalidMotionQueueEntryHandleValue
} from '@framework/motion/cubismmotionqueuemanager';
import type {
  DirectParameterPlanInput,
  DirectParameterPlanClockReader,
  DirectParameterPlanStartOptions,
  DirectParameterPlanTerminalStatus,
} from "./directparameterplan";
import type {
  ExternalAudioSignalSourceOptions,
  GazeTarget,
  IdleParameterPlanTerminalCallback,
  InteractionGazeInput,
  InteractionSwayInput,
  MotionResourceLifecycleCallbacks,
} from "../../../types/live2d-runtime";

let s_adapter_instance: LAppAdapter | null | undefined = null;

export class LAppAdapter implements BodyMotionPlayer {
  private _directParameterPlanError = "";
  public static getInstance(): LAppAdapter {
    if (s_adapter_instance == null) {
      s_adapter_instance = new LAppAdapter();
    }

    return s_adapter_instance;
  }

  /* gets */

  private getMgr(): LAppLive2DManager | null {
    return LAppLive2DManager.getExistingInstance();
  }

  private getModel(): LAppModel | null {
    return this.getMgr()?.getModel(0) ?? null;
  }

  /* motion */

  public startMotion(
    group: string,
    no: number,
    priority: number,
    callbacks?: MotionResourceLifecycleCallbacks
  ): CubismMotionQueueEntryHandle {
    const model = this.getModel();
    console.info("[LAppAdapter] motion resource start requested.", {
      group,
      index: no,
      priority,
      modelAvailable: model !== null,
    });
    const handle = model?.startMotion(group, no, priority, callbacks)
      ?? InvalidMotionQueueEntryHandleValue;
    console.info("[LAppAdapter] motion resource start completed.", {
      group,
      index: no,
      priority,
      handle,
      started: handle !== InvalidMotionQueueEntryHandleValue,
      error: model?.getMotionStartError?.() ?? "live2d_model_unavailable",
    });
    return handle;
  }

  public stopMotion(reason?: string): void {
    this.getModel()?.stopMotion(reason);
  }

  public getMotionStartError(): string {
    return this.getModel()?.getMotionStartError?.() ?? "";
  }

  public applyRuntimeEffectsSettings(settings: {
    ambientMotionEnabled: boolean;
    physicsResponseScale: number;
    protectedPhysicsOutputParameterIds: readonly string[];
  }): void {
    LAppDefine.applyRuntimeEffectsSettings(settings);
    const model = this.getModel();
    if (!settings.ambientMotionEnabled) {
      model?.stopAmbientMotion();
    }
    model?.setPhysicsResponseScale(settings.physicsResponseScale);
    model?.setPhysicsResponseProtectedParameterIds(
      settings.protectedPhysicsOutputParameterIds,
    );
  }

  public startDirectParameterPlan(
    plan: DirectParameterPlanInput,
    options?: DirectParameterPlanStartOptions,
  ): boolean {
    const model = this.getModel();
    if (!model) {
      this._directParameterPlanError = "live2d_model_unavailable";
      console.error("[LAppAdapter] direct parameter plan rejected: model unavailable.");
      return false;
    }
    console.info("[LAppAdapter] starting direct parameter plan.", {
      modelReady: true,
      mode: plan.mode,
      emotion: plan.emotion_label,
      parameterCount: Array.isArray(plan.parameters) ? plan.parameters.length : 0,
      durationMs: plan.timing?.duration_ms ?? null,
      runId: options?.runId ?? null,
    });
    const started = model.startDirectParameterPlan(plan, options);
    this._directParameterPlanError = started
      ? ""
      : model.getDirectParameterPlanError() || "direct_parameter_plan_rejected";
    console.info("[LAppAdapter] direct parameter plan start completed.", {
      started,
      runId: options?.runId ?? null,
      error: this._directParameterPlanError,
    });
    return started;
  }

  public updateDirectParameterStream(runId: string, open: boolean, plan?: DirectParameterPlanInput, fromMs?: number): boolean {
    return this.getModel()?.updateDirectParameterStream(runId, open, plan, fromMs) ?? false;
  }

  public stopDirectParameterPlan(
    reason?: string,
    status?: DirectParameterPlanTerminalStatus,
  ): void {
    this.getModel()?.stopDirectParameterPlan(reason, status);
  }

  public getDirectParameterPlanError(): string {
    return this.getModel()?.getDirectParameterPlanError?.()
      || this._directParameterPlanError;
  }

  public releaseActiveMotion(): boolean {
    return this.getModel()?.releaseActiveMotion() ?? false;
  }

  public beginExternalAudioSignalSource(
    sourceId: string,
    options?: ExternalAudioSignalSourceOptions,
  ): void {
    const model = this.getModel();
    if (!model) {
      throw new Error("live2d_model_unavailable");
    }
    model.beginExternalAudioSignalSource(sourceId, options);
  }

  public startInteractionSway(input: InteractionSwayInput): boolean {
    return this.getModel()?.startInteractionSway(input) ?? false;
  }
  public startIdleParameterPlan(
    plan: DirectParameterPlanInput,
    actionId?: string,
    source?: string | null,
    onTerminal?: IdleParameterPlanTerminalCallback,
    playbackClockReader?: DirectParameterPlanClockReader,
  ): boolean {
    return this.getModel()?.startIdleParameterPlan(
      plan,
      actionId,
      source,
      onTerminal,
      playbackClockReader,
    ) ?? false;
  }

  public releaseIdleParameterPlan(actionId?: string, reason?: string): void {
    this.getModel()?.releaseIdleParameterPlan(actionId, reason);
  }

  public startBodyMotionTrack(track: BodyMotionPlaybackTrack): boolean {
    return this.getModel()?.startBodyMotionTrack(track) ?? false;
  }

  public canStartBodyMotionTrack(track: BodyMotionPlaybackTrack): boolean {
    return this.getModel()?.canStartBodyMotionTrack(track) ?? false;
  }

  public cancelBodyMotionTrack(trackId?: string): void {
    this.getModel()?.cancelBodyMotionTrack(trackId);
  }

  public releaseBodyMotionTrack(trackId?: string): void {
    this.getModel()?.releaseBodyMotionTrack(trackId);
  }

  public getBodyMotionTrackError(): string {
    return this.getModel()?.getBodyMotionTrackError?.()
      || "live2d_model_unavailable";
  }

  public stopInteractionSway(): void {
    this.getModel()?.stopInteractionSway();
  }

  public startInteractionGaze(input: InteractionGazeInput): boolean {
    return this.getModel()?.startInteractionGaze(input) ?? false;
  }

  public updateInteractionGaze(target: GazeTarget): boolean {
    return this.getModel()?.updateInteractionGaze(target) ?? false;
  }

  public stopInteractionGaze(): void {
    this.getModel()?.stopInteractionGaze();
  }

  public endExternalAudioSignalSource(sourceId: string): void {
    const model = this.getModel();
    if (!model) {
      throw new Error("live2d_model_unavailable");
    }
    model.endExternalAudioSignalSource(sourceId);
  }

  public hasConfiguredLipSyncParameters(): boolean {
    const model = this.getModel();
    if (!model) {
      throw new Error("live2d_model_unavailable");
    }
    return model.hasConfiguredLipSyncParameters();
  }

}
