import type { CubismIdHandle } from "@framework/id/cubismid";
import type { GazeTarget } from "../../../types/live2d-runtime";
import type { CubismModel } from "@framework/model/cubismmodel";
import type { csmVector } from "@framework/type/csmvector";
import {
  ActiveParameterMixer,
  PARAMETER_MIX_PRIORITY,
  type ParameterContribution,
  resolveIdlePlanPriority,
  type ActiveIdlePlan,
  type ActiveDirectParameterFrameState,
  type ActiveInteractionGazeState,
  type ActiveInteractionSwayState,
  type MotionResourceParameterFrame,
  type ParameterFrameOwner,
} from "./parametermixer";
import {
  SpeechSignalRuntime,
  type ExternalAudioSignalSourceOptions,
  type ExternalAudioSignalFrame,
  type SpeechAudioFrame,
} from "./speechsignalruntime";
import type { ResolvedParameterFrameEntry } from "./parametermixer";
import type {
  IdleParameterPlanTerminalCallback,
  IdleParameterPlanTerminalEvent,
} from "../../../types/direct-parameter-plan";

export type { ExternalAudioSignalSourceOptions, ExternalAudioSignalFrame };

// The director admits one ambient candidate at a time. Keep a bounded release
// overlap budget so source handoffs can fade out without growing the runtime map.
const MAX_IDLE_PLAN_INSTANCES = 6;
const BODY_MOTION_RELEASE_MS = 160;

export interface ActiveParameterFrameFailure {
  owner: ParameterFrameOwner;
  reason: string;
}

export interface ActiveParameterFrameResult {
  failure: ActiveParameterFrameFailure | null;
  directPlanReleased: boolean;
  parameters: readonly ResolvedParameterFrameEntry[];
}

export interface ActiveBodyMotionTrack {
  trackId: string;
  fps: number;
  frameCount: number;
  playbackClockReader?: {
    getElapsedMs(): number | null;
  };
  onComplete?: () => void;
  channels: Array<{
    axisId: string;
    parameterIdRaw: string;
    parameterIndex: number;
    weight: number;
    values: number[];
  }>;
}

interface ActiveBodyMotionTrackState extends ActiveBodyMotionTrack {
  startedAtMs: number;
  releaseStartedAtMs: number | null;
}

interface PendingLipSyncDiagnosticFrame {
  sourceId: string;
  lipSyncIntensity: number;
  lipSyncContributionCount: number;
  parameters: readonly {
    parameterId: string;
    parameterIndex: number;
    baseValue: number;
    resolvedValue: number;
  }[];
}

/**
 * Owns AG99's active parameter sources. Cubism lifecycle, Physics, and draw
 * remain in LAppModel. It resolves ambient plans and foreground sources into
 * the active frame workspace before Physics.
 */
export class ActiveParameterRuntime {
  private readonly mixer = new ActiveParameterMixer();
  private readonly speechSignals = new SpeechSignalRuntime();
  private readonly getSpeechAudioGain = (axisId: string): number =>
    this.speechSignals.getSpeechAudioGain(axisId);
  private speechBindings: ActiveInteractionSwayState["bindings"] = [];
  private interactionSway: ActiveInteractionSwayState | null = null;
  private interactionGaze: ActiveInteractionGazeState | null = null;
  private readonly idlePlans = new Map<string, ActiveIdlePlan>();
  private bodyMotionTrack: ActiveBodyMotionTrackState | null = null;
  private idlePlanSequence = 0;
  private pendingLipSyncDiagnosticFrame: PendingLipSyncDiagnosticFrame | null = null;

  public startIdlePlan(
    state: ActiveDirectParameterFrameState,
    actionId?: string,
    source?: string,
    onTerminal?: IdleParameterPlanTerminalCallback,
  ): boolean {
    const normalizedActionId = actionId?.trim()
      || `ambient:${++this.idlePlanSequence}`;
    const hasActiveDuplicate = [...this.idlePlans.values()].some(
      (plan) => plan.actionId === normalizedActionId
        && plan.state.releaseStartedAtMs === null,
    );
    if (hasActiveDuplicate) return false;
    if (this.idlePlans.size >= MAX_IDLE_PLAN_INSTANCES) return false;
    const instanceId = `${normalizedActionId}:${++this.idlePlanSequence}`;
    const normalizedSource = source?.trim() || "ambient";
    state.sourceId = `idle:${normalizedSource}:${normalizedActionId}`;
    this.idlePlans.set(instanceId, {
      actionId: normalizedActionId,
      state,
      source: normalizedSource,
      priority: resolveIdlePlanPriority(normalizedSource),
      releaseReason: null,
      onTerminal,
    });
    return true;
  }

  /** Marks one or all ambient plans for parameter-level release. */
  public releaseIdlePlan(
    actionId?: string,
    reason = "idle_parameter_plan_released",
  ): void {
    const normalizedActionId = actionId?.trim() ?? "";
    const states = normalizedActionId
      ? [...this.idlePlans.values()].filter((plan) => plan.actionId === normalizedActionId)
      : [...this.idlePlans.values()];
    for (const plan of states) {
      if (plan.state.releaseStartedAtMs === null) {
        const clockElapsedMs = plan.state.playbackClockReader.getElapsedMs();
        plan.state.releaseStartedAtMs = Math.max(
          plan.state.presentationElapsedMs,
          clockElapsedMs !== null && Number.isFinite(clockElapsedMs)
            ? clockElapsedMs
            : 0,
        );
        plan.releaseReason = reason;
      }
    }
  }

  public startBodyMotionTrack(track: ActiveBodyMotionTrack): boolean {
    if (!this.canStartBodyMotionTrack(track)) return false;
    this.bodyMotionTrack = {
      ...track,
      startedAtMs: performance.now(),
      releaseStartedAtMs: null,
    };
    return true;
  }

  public canStartBodyMotionTrack(track: ActiveBodyMotionTrack): boolean {
    if (this.bodyMotionTrack !== null) return false;
    if (
      !track.trackId.trim()
      || track.fps !== 20
      || track.frameCount !== 40
      || track.channels.length === 0
    ) {
      return false;
    }
    const parameterIndices = new Set<number>();
    for (const channel of track.channels) {
      if (
        !channel.axisId.trim()
        || !channel.parameterIdRaw.trim()
        || !Number.isInteger(channel.parameterIndex)
        || channel.parameterIndex < 0
        || parameterIndices.has(channel.parameterIndex)
        || !Number.isFinite(channel.weight)
        || channel.weight <= 0
        || channel.weight > 1
        || channel.values.length !== track.frameCount
        || channel.values.some((value) => !Number.isFinite(value))
      ) {
        return false;
      }
      parameterIndices.add(channel.parameterIndex);
    }
    return true;
  }

  public releaseBodyMotionTrack(trackId?: string): void {
    const active = this.bodyMotionTrack;
    if (!active || (trackId && active.trackId !== trackId)) return;
    if (active.playbackClockReader) {
      this.bodyMotionTrack = null;
      return;
    }
    if (active.releaseStartedAtMs === null) {
      active.releaseStartedAtMs = performance.now();
    }
  }

  public cancelBodyMotionTrack(trackId?: string): void {
    const active = this.bodyMotionTrack;
    if (!active || (trackId && active.trackId !== trackId)) return;
    this.bodyMotionTrack = null;
  }

  public reset(): void {
    for (const plan of [...this.idlePlans.values()]) {
      this.removeIdlePlanState(plan.state, {
        actionId: plan.actionId,
        status: "stopped",
        reason: "active_parameter_runtime_reset",
      });
    }
    this.speechSignals.reset();
    this.speechBindings = [];
    this.interactionSway = null;
    this.interactionGaze = null;
    this.idlePlans.clear();
    this.bodyMotionTrack = null;
    this.pendingLipSyncDiagnosticFrame = null;
    this.mixer.reset();
  }

  public startInteractionSway(state: ActiveInteractionSwayState): void {
    this.interactionSway = state;
  }

  public stopInteractionSway(): void {
    this.interactionSway = null;
  }

  public ownsEyeParameters(ids: ReadonlySet<string>): boolean {
    const matches = (binding: { parameterIdRaw: string }) => ids.has(binding.parameterIdRaw);
    if (this.interactionGaze?.bindings.some(matches) || this.interactionSway?.bindings.some(matches)) {
      return true;
    }
    for (const plan of this.idlePlans.values()) {
      if (plan.state.semanticBindings.some(matches)) return true;
    }
    return false;
  }

  public get hasInteractionGaze(): boolean {
    return this.interactionGaze !== null;
  }

  public observePresentedGaze(model: CubismModel): void {
    const feedback = this.interactionGaze?.horizontalHeadFeedback;
    if (feedback) {
      const head = model.getParameterValueByIndex(feedback.index);
      feedback.eyeOffset = Number.isFinite(head) ? (head - feedback.neutral) * feedback.eyeUnitsPerHeadUnit : 0;
    }
  }

  public startInteractionGaze(state: ActiveInteractionGazeState): void {
    this.interactionGaze = state;
  }

  public updateInteractionGaze(target: GazeTarget): boolean {
    if (!this.interactionGaze || !Number.isFinite(target.horizontalRatio)
        || !Number.isFinite(target.verticalRatio)) return false;
    this.interactionGaze.target = target;
    return true;
  }

  public stopInteractionGaze(): void {
    this.interactionGaze = null;
  }

  public beginExternalAudioSignalSource(
    sourceId: string,
    options?: ExternalAudioSignalSourceOptions,
    bindings: ActiveInteractionSwayState["bindings"] = [],
  ): void {
    this.speechSignals.beginSource(sourceId, options);
    this.speechBindings = bindings;
  }

  public endExternalAudioSignalSource(sourceId: string): void {
    this.speechSignals.endSource(sourceId);
  }

  public advanceSpeechFrame(
    deltaTimeSeconds: number,
    includeLipSync: boolean,
  ) {
    return this.speechSignals.advanceFrame(deltaTimeSeconds, includeLipSync);
  }

  public beginFrame(
    model: CubismModel,
    source: string,
    deltaTimeSeconds: number,
  ): ActiveParameterFrameFailure | null {
    this.pendingLipSyncDiagnosticFrame = null;
    const reason = this.mixer.beginParameterFrame(model, source, deltaTimeSeconds);
    return reason ? { owner: "mixed", reason } : null;
  }

  public endFrame(model: CubismModel): void {
    this.mixer.endParameterFrame(model);
  }

  public commitFrame(model: CubismModel | null): ActiveParameterFrameFailure | null {
    const diagnosticFrame = this.pendingLipSyncDiagnosticFrame;
    this.pendingLipSyncDiagnosticFrame = null;
    if (!model) {
      return { owner: "mixed", reason: "parameter_mixer_model_unavailable" };
    }
    const preCommitValues = diagnosticFrame?.parameters.map((parameter) => {
      try {
        return model.getParameterValueByIndex(parameter.parameterIndex);
      } catch {
        return null;
      }
    }) ?? [];
    const reason = this.mixer.commitParameterFrame(model);
    if (reason) return { owner: "mixed", reason };
    if (diagnosticFrame) {
      try {
        this.speechSignals.markLipSyncDiagnosticFrameLogged(diagnosticFrame.sourceId);
        console.info("[LAppModel] Lip-sync parameter frame committed.", {
          mode: "lip_sync",
          audioSourceId: diagnosticFrame.sourceId,
          lipSyncIntensity: diagnosticFrame.lipSyncIntensity,
          lipSyncContributionCount: diagnosticFrame.lipSyncContributionCount,
          parameters: diagnosticFrame.parameters.map((parameter, index) => ({
            parameterId: parameter.parameterId,
            baseValue: parameter.baseValue,
            resolvedValue: parameter.resolvedValue,
            preCommitValue: preCommitValues[index],
            committedValue: model.getParameterValueByIndex(parameter.parameterIndex),
          })),
        });
      } catch (error) {
        console.error("[LAppModel] Lip-sync parameter diagnostic failed.", {
          audioSourceId: diagnosticFrame.sourceId,
          error,
        });
      }
    }
    return null;
  }

  public applyFrame(input: {
    model: CubismModel | null;
    directPlan: ActiveDirectParameterFrameState | null;
    motionResourceFrame?: MotionResourceParameterFrame;
    deltaTimeSeconds: number;
    speechRemainingMs?: number | null;
    externalContributions?: readonly ParameterContribution[];
    lipSyncEnabled: boolean;
    posture?: SpeechAudioFrame["posture"];
    lipSyncActive: boolean;
    lipSyncIntensity: number;
    mouthRound?: number;
    mouthWide?: number;
    lipSyncParameterIds: csmVector<CubismIdHandle>;
  }): ActiveParameterFrameResult {
    const frameDeltaMs = Math.max(0, Math.min(input.deltaTimeSeconds, 0.1)) * 1000;
    if (this.interactionSway) {
      this.interactionSway.elapsedMs += frameDeltaMs;
      const { elapsedMs, delayMs, attackMs, holdMs } = this.interactionSway;
      if (elapsedMs >= delayMs + attackMs + holdMs) {
        this.interactionSway = null;
      }
    }
    if (this.interactionGaze) {
      this.interactionGaze.elapsedMs += frameDeltaMs;
    }
    const posture = input.posture;
    const elapsedMs = performance.now();
    const speechPosture: ParameterContribution[] = posture ? this.speechBindings.map((binding): ParameterContribution => {
      const phaseLag = (binding.onsetDelayMs ?? 0) * 0.003;
      const ratio = Math.sin(posture.phase - phaseLag);
      const endpoint = ratio < 0 ? binding.negativeValue : binding.positiveValue;
      return {
        parameterIdRaw: binding.parameterIdRaw,
        parameterIndex: binding.parameterIndex,
        owner: "speech_posture",
        source: binding.axisId,
        priority: PARAMETER_MIX_PRIORITY.speechPosture,
        value: (endpoint - binding.neutralValue) * Math.abs(ratio),
        weight: binding.weight * posture.strength,
        operation: "offset",
        presentation: { node: binding.presentation, elapsedMs, timing: null },
      };
    }) : [];
    const frameInput = {
      ...input,
      speechRemainingMs: posture?.remainingMs,
      speechPosture,
      externalContributions: [
        ...(input.externalContributions ?? []),
        ...this.collectBodyMotionContributions(input.model),
      ],
      bodyMotionParameterIndices: new Set(
        this.bodyMotionTrack?.channels.map((channel) => channel.parameterIndex) ?? [],
      ),
      idlePlans: [...this.idlePlans.values()],
      interactionSway: this.interactionSway,
      interactionGaze: this.interactionGaze,
      getSpeechAudioGain: this.getSpeechAudioGain,
    };
    let execution = this.mixer.resolveActiveFrame(frameInput);
    if (execution.ok === false && execution.owner === "idle_motion") {
      console.warn("[IdleMotion] mixer source rejected.", execution.reason);
      for (const state of execution.failedIdlePlans ?? []) {
        const plan = [...this.idlePlans.values()].find((item) => item.state === state);
        this.removeIdlePlanState(state, {
          actionId: plan?.actionId ?? "",
          status: "failed",
          reason: execution.reason,
        });
      }
      execution = this.mixer.resolveActiveFrame({
        ...frameInput,
        deltaTimeSeconds: 0,
        idlePlans: [...this.idlePlans.values()],
      });
    }
    if (execution.ok === false) {
      return {
        failure: {
          owner: execution.owner,
          reason: execution.reason,
        },
        directPlanReleased: false,
        parameters: [],
      };
    }
    for (const state of execution.releasedIdlePlans) {
      const plan = [...this.idlePlans.values()].find((item) => item.state === state);
      if (!plan) continue;
      this.removeIdlePlanState(state, {
        actionId: plan.actionId,
        status: plan.releaseReason ? "stopped" : "completed",
        ...(plan.releaseReason ? { reason: plan.releaseReason } : {}),
      });
    }

    const planState = input.directPlan;
    if (this.speechSignals.onSpeechPosture && !input.directPlan && execution.parameters.some(p =>
      Math.abs(p.value - p.baseValue) > 0.001 && p.contributions.some(c => c.owner === "speech_posture" && c.weight > 0),
    )) {
      this.speechSignals.onSpeechPosture();
      this.speechSignals.onSpeechPosture = undefined;
    }
    const lipSyncDiagnosticSourceId = execution.lipSyncContributionCount > 0
      ? this.speechSignals.getLipSyncDiagnosticSourceId(input.lipSyncIntensity)
      : null;
    if (execution.directPlan.shouldLogFrame && planState) {
      console.info("[LAppModel] Active parameter frame resolved.", {
        runId: (planState as ActiveDirectParameterFrameState & { runId?: string }).runId ?? null,
        mode: planState.mode,
        emotion: planState.emotionLabel,
        elapsedMs: execution.directPlan.elapsedMs,
        bindingCount: planState.semanticBindings.length,
        contributionCount: execution.directPlan.contributions.length,
        allBindingsActivated: execution.directPlan.allBindingsActivated,
        nominalReleaseReached: execution.directPlan.nominalReleaseReached,
        parameters: execution.parameters.map((parameter) => ({
          parameterId: parameter.parameterIdRaw,
          baseValue: parameter.baseValue,
          unclampedValue: parameter.unclampedValue,
          value: parameter.value,
          clamped: parameter.clamped,
          contributions: parameter.contributions,
        })),
      });
      planState.diagnosticFrameCount += 1;
    }
    if (lipSyncDiagnosticSourceId) {
      this.pendingLipSyncDiagnosticFrame = {
        sourceId: lipSyncDiagnosticSourceId,
        lipSyncIntensity: input.lipSyncIntensity,
        lipSyncContributionCount: execution.lipSyncContributionCount,
        parameters: execution.parameters
          .filter((parameter) => parameter.contributions.some(
            (contribution) => contribution.owner === "lip_sync",
          ))
          .map((parameter) => ({
            parameterId: parameter.parameterIdRaw,
            parameterIndex: parameter.parameterIndex,
            baseValue: parameter.baseValue,
            resolvedValue: parameter.value,
          })),
      };
    }
    return {
      failure: null,
      directPlanReleased: execution.directPlan.released && planState !== null,
      parameters: execution.parameters,
    };
  }

  private removeIdlePlanState(
    state: ActiveDirectParameterFrameState,
    event: IdleParameterPlanTerminalEvent,
  ): void {
    for (const [instanceId, current] of this.idlePlans) {
      if (current.state === state) {
        this.idlePlans.delete(instanceId);
        try {
          current.onTerminal?.(event);
        } catch (error) {
          console.warn("[ActiveParameterRuntime] idle plan terminal observer failed.", {
            ...event,
            error,
          });
        }
        return;
      }
    }
  }

  private collectBodyMotionContributions(
    model: CubismModel | null,
  ): ParameterContribution[] {
    const active = this.bodyMotionTrack;
    if (!active || !model) return [];
    const durationMs = active.frameCount / active.fps * 1000;
    const playbackElapsedMs = active.playbackClockReader?.getElapsedMs();
    if (active.playbackClockReader && playbackElapsedMs === null) return [];
    const elapsedMs = active.playbackClockReader
      ? Math.max(0, playbackElapsedMs ?? 0)
      : Math.max(0, performance.now() - active.startedAtMs);
    if (elapsedMs >= durationMs) {
      if (active.playbackClockReader) {
        this.bodyMotionTrack = null;
        active.onComplete?.();
        return [];
      }
      if (active.releaseStartedAtMs === null) {
        active.releaseStartedAtMs = active.startedAtMs + durationMs;
      }
    }
    const now = performance.now();
    if (
      active.releaseStartedAtMs !== null
      && now >= active.releaseStartedAtMs + BODY_MOTION_RELEASE_MS
    ) {
      this.bodyMotionTrack = null;
      return [];
    }

    const framePosition = Math.min(durationMs, elapsedMs) * active.fps / 1000;
    const frameIndex = Math.min(active.frameCount - 1, Math.floor(framePosition));
    const nextFrameIndex = Math.min(active.frameCount - 1, frameIndex + 1);
    const frameRatio = framePosition - frameIndex;
    const releaseWeight = active.releaseStartedAtMs === null
      ? 1
      : 1 - smoothstep((now - active.releaseStartedAtMs) / BODY_MOTION_RELEASE_MS);
    return active.channels.map((channel) => ({
      parameterIdRaw: channel.parameterIdRaw,
      parameterIndex: channel.parameterIndex,
      owner: "body_motion",
      source: `body_motion:${active.trackId}:${channel.axisId}`,
      handoffKey: `body_motion:${active.trackId}`,
      value: channel.values[frameIndex]
        + (channel.values[nextFrameIndex] - channel.values[frameIndex]) * frameRatio,
      weight: channel.weight * releaseWeight,
      priority: PARAMETER_MIX_PRIORITY.bodyMotion,
    }));
  }

  public disableLipSync(reason: string): void {
    this.speechSignals.disableLipSync(reason);
  }

  public failActiveSource(reason: string): void {
    this.speechSignals.failActiveSource(reason);
  }

  public hasConfiguredLipSyncParameters(
    model: CubismModel | null,
    lipSyncParameterIds: csmVector<CubismIdHandle>,
  ): boolean {
    if (!model || lipSyncParameterIds.getSize() === 0) {
      return false;
    }
    for (let index = 0; index < lipSyncParameterIds.getSize(); index += 1) {
      const parameterIndex = model.getParameterIndex(lipSyncParameterIds.at(index));
      if (!isWritableParameterIndex(model, parameterIndex)) {
        return false;
      }
      const minValue = model.getParameterMinimumValue(parameterIndex);
      const defaultValue = model.getParameterDefaultValue(parameterIndex);
      const maxValue = model.getParameterMaximumValue(parameterIndex);
      if (
        !Number.isFinite(minValue)
        || !Number.isFinite(defaultValue)
        || !Number.isFinite(maxValue)
        || minValue > defaultValue
        || defaultValue >= maxValue
      ) {
        return false;
      }
    }
    return true;
  }
}

function smoothstep(value: number): number {
  const x = Math.max(0, Math.min(1, value));
  return x * x * (3 - 2 * x);
}

function isWritableParameterIndex(model: CubismModel, parameterIndex: number): boolean {
  return parameterIndex >= 0 && parameterIndex < model.getParameterCount();
}
