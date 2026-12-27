import { CubismFramework } from "@framework/live2dcubismframework";
import type { CubismIdHandle } from "@framework/id/cubismid";
import type { GazeTarget } from "../../../types/live2d-runtime";
import type {
  CubismModel,
  CubismParameterFrame,
} from "@framework/model/cubismmodel";
import type { csmVector } from "@framework/type/csmvector";
import type { DirectParameterExecutionPlan } from "./directparameterplan";
import {
  resolveParameterPresentationFrame,
  resolveParameterPresentationTrack,
  type ParameterPresentationNode,
  type ParameterPresentationTrackPoint,
} from "./parameterpresentation";

export const PARAMETER_MIX_PRIORITY = {
  motionResource: 0,
  ambientLocal: 20,
  ambientMaterial: 26,
  ambientModelPassive: 32,
  preAction: 35,
  idleMotion: 20,
  expression: 50,
  drag: 60,
  speechGaze: 70,
  breath: 80,
  speechPosture: 110,
  interactionSway: 105,
  interactionGaze: 60,
  bodyMotion: 90,
  directPlan: 100,
  automaticBlink: 180,
  lipSync: 200,
} as const;

export function resolveIdlePlanPriority(source: string): number {
  switch (source) {
    case "pre_action":
      return PARAMETER_MIX_PRIORITY.preAction;
    case "model_passive":
      return PARAMETER_MIX_PRIORITY.ambientModelPassive;
    case "material_composition":
      return PARAMETER_MIX_PRIORITY.ambientMaterial;
    case "local":
      return PARAMETER_MIX_PRIORITY.ambientLocal;
    default:
      return PARAMETER_MIX_PRIORITY.idleMotion;
  }
}

export type ParameterContributionOwner =
  | "motion_resource"
  | "idle_motion"
  | "speech_posture"
  | "interaction_sway"
  | "interaction_gaze"
  | "body_motion"
  | "direct_plan"
  | "pose_release"
  | "lip_sync"
  | "drag"
  | "speech_gaze"
  | "automatic_blink"
  | "expression"
  | "breath";
export type ParameterFrameOwner = ParameterContributionOwner | "mixed";

export interface DirectSemanticParameterBinding {
  axisId: string;
  parameterIdRaw: string;
  activationAtMs: number;
  targetValue: number;
  neutralTargetValue: number;
  weight: number;
  keyframes: ParameterPresentationTrackPoint[];
  modulationAmplitude: number;
  modulationDirection: number;
  modulationDelayMs: number;
  modulationPoints: ParameterPresentationTrackPoint[];
  modulation: {
    kind: string;
    preset: string;
    amplitude: number | null;
    direction: number | null;
    delayMs: number | null;
    points: Array<{
      atMs: number;
      transitionMs: number;
      value: number;
    }>;
  } | null;
  maxSpeechOffset: number;
  parameterIndex: number;
  presentation: ParameterPresentationNode;
}

export interface ActiveDirectParameterFrameState {
  sourceId?: string;
  mode: "expressive" | "idle";
  emotionLabel: string;
  timing: DirectParameterExecutionPlan["timing"];
  semanticBindings: DirectSemanticParameterBinding[];
  playbackClockReader: { getElapsedMs: () => number | null };
  presentationElapsedMs: number;
  diagnosticFrameCount: number;
  streamOpen?: boolean;
  /** Set only after every binding has activated and the active target settled. */
  releaseStartedAtMs: number | null;
}

export interface ActiveIdlePlan {
  actionId: string;
  state: ActiveDirectParameterFrameState;
  source: string;
  priority: number;
  releaseReason: string | null;
  onTerminal?: (event: {
    actionId: string;
    status: "completed" | "stopped" | "failed" | "rejected";
    reason?: string;
  }) => void;
}

export interface ActiveInteractionSwayBinding {
  targetComponent?: keyof GazeTarget;
  onsetDelayMs?: number;
  axisId: string;
  parameterIdRaw: string;
  parameterIndex: number;
  neutralValue: number;
  negativeValue: number;
  positiveValue: number;
  weight: number;
  presentation: ParameterPresentationNode;
}

export interface ActiveInteractionSwayState {
  startedAtMs: number;
  delayMs: number;
  attackMs: number;
  holdMs: number;
  targetRatio: number;
  elapsedMs: number;
  bindings: ActiveInteractionSwayBinding[];
}

export interface ActiveInteractionGazeState {
  horizontalHeadFeedback?: { index: number; neutral: number; eyeUnitsPerHeadUnit: number; eyeOffset: number };
  target: GazeTarget;
  startedAtMs: number;
  elapsedMs: number;
  bindings: ActiveInteractionSwayBinding[];
  timing: DirectParameterExecutionPlan["timing"];
}

export interface ParameterContribution {
  parameterIdRaw: string;
  parameterIndex: number;
  owner: ParameterContributionOwner;
  source: string;
  handoffKey?: string;
  value: number;
  weight: number;
  priority: number;
  operation?: "blend" | "offset" | "multiply";
  presentation?: {
    node: ParameterPresentationNode;
    elapsedMs: number;
    timing: DirectParameterExecutionPlan["timing"] | null;
    retainAtZero?: boolean;
  };
}

export interface MotionResourceParameterFrame {
  source: string;
  baseValues: Float32Array;
  targetValues: Float32Array;
}

export type ParameterBaseSnapshot =
  | {
      parameterId: CubismIdHandle;
      parameterIdRaw: string;
      writable: true;
      baseValue: number;
      minimumValue: number;
      maximumValue: number;
    }
  | {
      writable: false;
    };

export interface ResolvedParameterContribution {
  owner: ParameterContributionOwner;
  source: string;
  value: number;
  weight: number;
  priority: number;
  resolvedValue: number;
}

export interface ResolvedParameterFrameEntry {
  range: number;
  parameterId: CubismIdHandle;
  parameterIdRaw: string;
  parameterIndex: number;
  owner: ParameterFrameOwner;
  baseValue: number;
  unclampedValue: number;
  value: number;
  clamped: boolean;
  contributions: ResolvedParameterContribution[];
}

export type ActiveParameterMixerResolution =
  | {
      ok: true;
      parameters: ResolvedParameterFrameEntry[];
      directPresentationSettled: boolean;
      idlePresentationSettledByHandoff: ReadonlyMap<string, boolean>;
    }
  | {
      ok: false;
      reason: string;
      owner: ParameterFrameOwner;
    };

export interface DirectPlanContributionCollection {
  contributions: ParameterContribution[];
  failure: string | null;
  shouldLogFrame: boolean;
  elapsedMs: number | null;
  allBindingsActivated: boolean;
  nominalReleaseReached: boolean;
  releaseEligible: boolean;
  released: boolean;
}

const EMPTY_DIRECT_PLAN_COLLECTION: DirectPlanContributionCollection = {
  contributions: [],
  failure: null,
  shouldLogFrame: false,
  elapsedMs: null,
  allBindingsActivated: false,
  nominalReleaseReached: false,
  releaseEligible: false,
  released: false,
};

const EMPTY_PARAMETER_BASE_SNAPSHOTS: ReadonlyMap<number, ParameterBaseSnapshot> =
  new Map();

export interface ActiveParameterFrameInput {
  idlePlans?: readonly ActiveIdlePlan[];
  motionResourceFrame?: MotionResourceParameterFrame;
  speechRemainingMs?: number | null;
  externalContributions?: readonly ParameterContribution[];
  bodyMotionParameterIndices?: ReadonlySet<number>;
  speechPosture?: readonly ParameterContribution[];
  model: CubismModel | null;
  directPlan: ActiveDirectParameterFrameState | null;
  deltaTimeSeconds: number;
  interactionSway: ActiveInteractionSwayState | null;
  interactionGaze: ActiveInteractionGazeState | null;
  lipSyncEnabled: boolean;
  lipSyncActive: boolean;
  lipSyncIntensity: number;
  mouthRound?: number;
  mouthWide?: number;
  lipSyncParameterIds: csmVector<CubismIdHandle>;
  getSpeechAudioGain: (axisId: string) => number;
}

export type ActiveParameterFrameExecution =
  | {
      ok: true;
      parameters: ResolvedParameterFrameEntry[];
      directPlan: DirectPlanContributionCollection;
      idlePlans: readonly DirectPlanContributionCollection[];
      releasedIdlePlans: readonly ActiveDirectParameterFrameState[];
      lipSyncContributionCount: number;
    }
  | {
      ok: false;
      reason: string;
      owner: ParameterFrameOwner;
      failedIdlePlans?: readonly ActiveDirectParameterFrameState[];
    };

/**
 * Owns raw contribution collection, multi-source target synthesis, one response
 * pass and one frozen Cubism base snapshot. It also owns the sole commit from
 * the frame workspace into Cubism Core after all simulation stages complete.
 */
export class ActiveParameterMixer implements CubismParameterFrame {
  // Bindings are per audio attachment. A short tail can settle naturally
  // before a longer voiced tail gradually takes back the released parameter.
  private parameterOrder: number[] = [];
  private readonly frameContributions: ParameterContribution[] = [];
  private readonly frameGroups = new Map<number, {
    parameterIdRaw: string;
    contributions: ParameterContribution[];
  }>();
  private readonly lipSyncParameterIndices = new WeakMap<CubismModel, Map<string, number>>();
  private readonly lipSyncParameterMetadata = new WeakMap<CubismModel, Map<number, {
    parameterIdRaw: string;
    minimumValue: number;
    defaultValue: number;
    maximumValue: number;
  }>>();
  private speechClaimedAt = new WeakMap<ParameterPresentationNode, number>();
  private lastPresentations = new Map<number, {
    node: ParameterPresentationNode; elapsedMs: number; presentedValue: number;
  }>();
  private parameterFrameValues = new Float32Array(0);
  private activeParameterFrameModel: CubismModel | null = null;
  private committedValueBackup = new Float32Array(0);
  private readonly lastParameterFrameStates = new Map<number, {
    source: string;
    value: number;
    velocity: number;
  }>();
  private readonly frameParameterSources = new Map<number, string>();
  private activeParameterFrameSource = "model_base";
  private activeParameterFrameDeltaSeconds = 0;

  public reset(): void {
    this.lastPresentations.clear();
    this.lastParameterFrameStates.clear();
    this.frameParameterSources.clear();
  }

  public get parameterCount(): number {
    return this.parameterFrameValues.length;
  }

  public beginParameterFrame(
    model: CubismModel,
    source = "model_base",
    deltaTimeSeconds = 0,
  ): string | null {
    if (this.activeParameterFrameModel !== null) {
      return "parameter_mixer_frame_already_active";
    }
    const parameterCount = model.getParameterCount();
    const coreValues = model.getModel().parameters.values;
    if (coreValues.length !== parameterCount) {
      return "parameter_mixer_frame_size_mismatch";
    }
    if (this.parameterFrameValues.length !== parameterCount) {
      this.parameterFrameValues = new Float32Array(parameterCount);
    }
    this.parameterFrameValues.set(coreValues);
    this.activeParameterFrameSource = source.trim() || "model_base";
    this.activeParameterFrameDeltaSeconds = Number.isFinite(deltaTimeSeconds)
      ? Math.max(0, Math.min(deltaTimeSeconds, 0.1))
      : 0;
    this.frameParameterSources.clear();
    try {
      model.beginParameterFrame(this);
    } catch (error) {
      return `parameter_mixer_frame_start_failed:${error instanceof Error ? error.message : String(error)}`;
    }
    this.activeParameterFrameModel = model;
    return null;
  }

  public endParameterFrame(model: CubismModel): void {
    if (this.activeParameterFrameModel !== model) {
      return;
    }
    model.endParameterFrame();
    this.activeParameterFrameModel = null;
  }

  public getValue(parameterIndex: number): number {
    if (
      this.activeParameterFrameModel === null
      || parameterIndex < 0
      || parameterIndex >= this.parameterFrameValues.length
    ) {
      throw new RangeError("parameter_mixer_frame_index_out_of_range");
    }
    return this.parameterFrameValues[parameterIndex];
  }

  public setValue(
    parameterIndex: number,
    value: number,
    weight: number,
  ): void {
    if (
      this.activeParameterFrameModel === null
      || parameterIndex < 0
      || parameterIndex >= this.parameterFrameValues.length
    ) {
      throw new RangeError("parameter_mixer_frame_index_out_of_range");
    }
    this.parameterFrameValues[parameterIndex] = weight === 1
      ? value
      : this.parameterFrameValues[parameterIndex] * (1 - weight) + value * weight;
  }

  public copyValuesTo(target: Float32Array): void {
    if (
      this.activeParameterFrameModel === null
      || target.length !== this.parameterFrameValues.length
    ) {
      throw new RangeError("parameter_mixer_frame_copy_size_mismatch");
    }
    target.set(this.parameterFrameValues);
  }

  public resolveActiveFrame(
    input: ActiveParameterFrameInput,
  ): ActiveParameterFrameExecution {
    const model = input.model;
    if (!model) {
      return { ok: false, owner: "mixed", reason: "parameter_mixer_model_unavailable" };
    }

    const hasLipSyncSource = input.lipSyncEnabled
      && input.lipSyncActive
      && input.lipSyncParameterIds.getSize() > 0;
    const idleStates = input.idlePlans ?? [];
    if (
      input.directPlan === null
      && idleStates.length === 0
      && !input.motionResourceFrame
      && !input.externalContributions?.length
      && input.interactionSway === null
      && input.interactionGaze === null
      && !input.speechPosture?.length
      && !hasLipSyncSource
      && this.lastPresentations.size === 0
    ) {
      // Most idle frames have no active parameter source. Avoid rebuilding the
      // contribution graph and base snapshots when there is nothing to write.
      return {
        ok: true,
        parameters: [],
        directPlan: EMPTY_DIRECT_PLAN_COLLECTION,
        idlePlans: [],
        releasedIdlePlans: [],
        lipSyncContributionCount: 0,
      };
    }

    const directPlan = this.collectDirectPlanContributions(
      input.directPlan,
      input.getSpeechAudioGain,
      input.deltaTimeSeconds,
    );
    if (directPlan.failure) {
      return { ok: false, owner: "direct_plan", reason: directPlan.failure };
    }
    const motionResourceContributions = this.collectMotionResourceContributions(
      input.motionResourceFrame,
      model,
    );
    if (typeof motionResourceContributions === "string") {
      return {
        ok: false,
        owner: "motion_resource",
        reason: motionResourceContributions,
      };
    }
    const claimedParameters = new Set(
      directPlan.releaseEligible ? [] : directPlan.contributions.map((contribution) => contribution.parameterIndex),
    );
    const idlePlanCollections: Array<{
      state: ActiveDirectParameterFrameState;
      collection: DirectPlanContributionCollection;
    }> = [];
    for (const idlePlan of idleStates) {
      const idleState = idlePlan.state;
      const collection = this.collectDirectPlanContributions(
        idleState, () => 0, input.deltaTimeSeconds,
      );
      if (collection.failure) {
        return {
          ok: false,
          owner: "idle_motion",
          reason: collection.failure,
          failedIdlePlans: [idleState],
        };
      }
      if (collection.elapsedMs !== null) {
        const attackElapsed = idleState.releaseStartedAtMs === null
          ? collection.elapsedMs
          : Math.min(collection.elapsedMs, idleState.releaseStartedAtMs);
        const attack = smoothstep(
          Math.min(1, attackElapsed / Math.max(1, idleState.timing.blendInMs)),
        );
        // Foreground bindings reserve ambient parameters. Pre-action is a
        // short-lived candidate and remains in the graph so the final plan can
        // take over the same axis through the normal priority resolver.
        collection.contributions = collection.contributions
          .filter((c) => (
            idlePlan.source === "pre_action"
            || !claimedParameters.has(c.parameterIndex)
          ))
          .map((c) => ({
            ...c,
            owner: "idle_motion",
            source: `idle_motion:${idlePlan.source}:${c.parameterIdRaw}`,
            handoffKey: `idle_motion:${idlePlan.state.sourceId ?? idlePlan.actionId}`,
            priority: idlePlan.priority,
            weight: c.weight * attack,
          }));
        if (idleState.releaseStartedAtMs === null && collection.nominalReleaseReached) {
          idleState.releaseStartedAtMs = collection.elapsedMs;
        }
      }
      idlePlanCollections.push({ state: idleState, collection });
    }
    const interactionSway = this.collectInteractionSwayContributions(input.interactionSway);
    const interactionGaze = this.collectInteractionGazeContributions(input.interactionGaze);
    const lipSyncContributions = this.collectLipSyncContributions(input, model);
    if (typeof lipSyncContributions === "string") {
      return { ok: false, owner: "lip_sync", reason: lipSyncContributions };
    }

    const speechPosture: ParameterContribution[] = [];
    for (const contribution of input.speechPosture ?? []) {
      const frame = contribution.presentation;
      if (!frame) continue;
      if (claimedParameters.has(contribution.parameterIndex)) {
        this.speechClaimedAt.set(frame.node, frame.elapsedMs);
        continue;
      }
      const claimedAt = this.speechClaimedAt.get(frame.node);
      const remaining = input.speechRemainingMs;
      const attack = claimedAt === undefined ? 1 : remaining == null
        ? smoothstep((frame.elapsedMs - claimedAt - 160) / 280)
        : smoothstep((frame.elapsedMs - claimedAt) / 240);
      const weight = remaining == null ? attack : attack * smoothstep(remaining / 320);
      if (weight > 0) {
        speechPosture.push({
          ...contribution,
          weight: contribution.weight * weight,
        });
      }
    }

    const contributions = this.frameContributions;
    contributions.length = 0;
    contributions.push(...motionResourceContributions);
    for (const { collection } of idlePlanCollections) {
      contributions.push(...collection.contributions);
    }
    contributions.push(
      ...(input.externalContributions ?? []),
      ...speechPosture,
      ...interactionSway.contributions,
      ...interactionGaze.contributions,
      ...lipSyncContributions,
    );
    let remainingBindings: DirectSemanticParameterBinding[] | undefined;
    if (input.directPlan && directPlan.releaseEligible) {
      // Its blend-out is over. A parameter taken over by another source now
      // settles on that source's clock and cannot delay the segment terminal.
      for (const contribution of contributions) {
        if (contribution.owner !== "lip_sync" && contribution.weight > 0) claimedParameters.add(contribution.parameterIndex);
      }
      const remaining = directPlan.contributions.filter((c) => !claimedParameters.has(c.parameterIndex));
      if (remaining.length < directPlan.contributions.length) {
        directPlan.contributions = remaining;
        remainingBindings = input.directPlan.semanticBindings.filter(
          (binding) => !claimedParameters.has(binding.parameterIndex),
        );
      }
    }
    contributions.push(...directPlan.contributions);
    const bodyMotionParameterIndices = input.bodyMotionParameterIndices;
    if (bodyMotionParameterIndices?.size) {
      let writeIndex = 0;
      for (const contribution of contributions) {
        if (
          bodyMotionParameterIndices.has(contribution.parameterIndex)
          && contribution.owner !== "body_motion"
          && contribution.owner !== "lip_sync"
        ) {
          continue;
        }
        contributions[writeIndex] = contribution;
        writeIndex += 1;
      }
      contributions.length = writeIndex;
    }
    // Once a source has gone, finish its visible response on the render clock.
    // This also covers ambient plans whose timed fade ends before the pose settles.
    for (const contribution of contributions) {
      if (contribution.owner !== "lip_sync") claimedParameters.add(contribution.parameterIndex);
    }
    for (const [parameterIndex, previous] of this.lastPresentations) {
      if ((!previous.node.drivenOffset && !previous.node.velocity)
        || claimedParameters.has(parameterIndex)) {
        continue;
      }
      contributions.push({
        parameterIdRaw: previous.node.parameterId,
        parameterIndex,
        owner: "pose_release",
        source: "pose_release",
        value: previous.node.neutralValue,
        weight: 0,
        priority: 0,
        presentation: {
          node: previous.node,
          elapsedMs: previous.elapsedMs + Math.max(0, input.deltaTimeSeconds) * 1000,
          timing: null,
          retainAtZero: true,
        },
      });
    }
    const resolution = this.resolveFrame(
      contributions,
      this.captureParameterBaseSnapshots(model, contributions, input.motionResourceFrame),
      this.activeParameterFrameSource,
    );
    if (resolution.ok === false) {
      return {
        ok: false,
        owner: resolution.owner,
        reason: resolution.reason,
        ...(resolution.owner === "idle_motion"
          ? { failedIdlePlans: idlePlanCollections.map(({ state }) => state) }
          : {}),
      };
    }

    const directPlanExecution = {
      ...directPlan,
      released: directPlan.releaseEligible && resolution.directPresentationSettled,
    };
    const releasedIdlePlans: ActiveDirectParameterFrameState[] = [];
    const idlePlanExecutions = idlePlanCollections.map(({ state, collection }) => {
      const sourceKey = `idle_motion:${state.sourceId ?? ""}`;
      const presentationSettled = resolution.idlePresentationSettledByHandoff.get(sourceKey) ?? true;
      const released = collection.releaseEligible && presentationSettled;
      if (released) {
        releasedIdlePlans.push(state);
      }
      return { ...collection, released };
    });

    if (
      input.directPlan
      && input.directPlan.releaseStartedAtMs === null
      && directPlan.elapsedMs !== null
      && !input.directPlan.streamOpen
      && directPlan.nominalReleaseReached
      && directPlan.allBindingsActivated
    ) {
      input.directPlan.releaseStartedAtMs = directPlan.elapsedMs;
    }

    const previousValues = resolution.parameters.map((parameter) => ({
      parameter,
      value: model.getParameterValueByIndex(parameter.parameterIndex),
    }));
    const restorePreviousValues = () => {
      for (const { parameter, value } of previousValues) {
        try {
          model.setParameterValueByIndex(parameter.parameterIndex, value);
        } catch (error) {
          console.error("[ParameterMixer] Failed to restore a rejected frame.", {
            parameterId: parameter.parameterIdRaw,
            error,
          });
        }
      }
    };
    for (const parameter of resolution.parameters) {
      try {
        model.setParameterValueById(parameter.parameterId, parameter.value);
        const readbackValue = model.getParameterValueByIndex(parameter.parameterIndex);
        if (Math.abs(readbackValue - parameter.value) <= 0.001) continue;
        restorePreviousValues();
        return {
          ok: false,
          owner: parameter.owner,
          reason: `parameter_mixer_write_mismatch:${parameter.parameterIdRaw}`,
          ...(parameter.owner === "idle_motion"
            ? { failedIdlePlans: idlePlanCollections.map(({ state }) => state) }
            : {}),
        };
      } catch (error) {
        restorePreviousValues();
        return {
          ok: false,
          owner: parameter.owner,
          reason: `parameter_mixer_write_exception:${parameter.parameterIdRaw}:${error instanceof Error ? error.message : String(error)}`,
          ...(parameter.owner === "idle_motion"
            ? { failedIdlePlans: idlePlanCollections.map(({ state }) => state) }
            : {}),
        };
      }
    }

    // Commit the handoff after the frame succeeds. A retry can still use the
    // original bindings, but a later frame cannot reclaim a released axis.
    if (input.directPlan && remainingBindings) {
      input.directPlan.semanticBindings = remainingBindings;
    }
    return {
      ok: true,
      parameters: resolution.parameters,
      directPlan: directPlanExecution,
      idlePlans: idlePlanExecutions,
      releasedIdlePlans,
      lipSyncContributionCount: lipSyncContributions.length,
    };
  }

  public commitParameterFrame(model: CubismModel): string | null {
    const parameterCount = model.getParameterCount();
    if (
      this.activeParameterFrameModel !== model
      || this.parameterFrameValues.length !== parameterCount
    ) {
      return "parameter_mixer_frame_not_active";
    }
    const frameValues = this.parameterFrameValues;
    const coreValues = model.getModel().parameters.values;
    if (frameValues.length !== parameterCount || coreValues.length !== parameterCount) {
      return "parameter_mixer_frame_size_mismatch";
    }
    if (this.committedValueBackup.length !== parameterCount) {
      this.committedValueBackup = new Float32Array(parameterCount);
    }
    this.committedValueBackup.set(coreValues);

    for (let index = 0; index < parameterCount; index += 1) {
      const value = frameValues[index];
      const minimumValue = model.getParameterMinimumValue(index);
      const maximumValue = model.getParameterMaximumValue(index);
      if (
        !Number.isFinite(value)
        || !Number.isFinite(minimumValue)
        || !Number.isFinite(maximumValue)
        || minimumValue > maximumValue
      ) {
        return `parameter_mixer_invalid_frame_value:${index}`;
      }
      frameValues[index] = clamp(value, minimumValue, maximumValue);
    }

    model.endParameterFrame();
    this.activeParameterFrameModel = null;
    try {
      for (let index = 0; index < parameterCount; index += 1) {
        model.setParameterValueByIndex(index, frameValues[index]);
        if (Math.abs(model.getParameterValueByIndex(index) - frameValues[index]) > 0.001) {
          throw new Error(`parameter_mixer_commit_mismatch:${index}`);
        }
      }
    } catch (error) {
      for (let index = 0; index < parameterCount; index += 1) {
        try {
          model.setParameterValueByIndex(index, this.committedValueBackup[index]);
        } catch (restoreError) {
          console.error("[ParameterMixer] Failed to restore a rejected frame commit.", {
            parameterIndex: index,
            error: restoreError,
          });
        }
      }
      return `parameter_mixer_frame_commit_failed:${error instanceof Error ? error.message : String(error)}`;
    }

    const deltaSeconds = this.activeParameterFrameDeltaSeconds;
    for (let index = 0; index < parameterCount; index += 1) {
      const value = frameValues[index];
      const previousValue = this.committedValueBackup[index];
      const previous = this.lastParameterFrameStates.get(index);
      const velocity = deltaSeconds > 0
        ? (value - previousValue) / deltaSeconds
        : 0;
      this.lastParameterFrameStates.set(index, {
        source: this.frameParameterSources.get(index) ?? this.activeParameterFrameSource,
        value,
        velocity: Number.isFinite(velocity) ? velocity : previous?.velocity ?? 0,
      });
    }
    return null;
  }

  public resolveFrame(
    contributions: readonly ParameterContribution[],
    baseSnapshots: ReadonlyMap<number, ParameterBaseSnapshot>,
    baseSource = "model_base",
  ): ActiveParameterMixerResolution {
    if (contributions.length === 0) {
      this.lastPresentations.clear();
      return {
        ok: true,
        parameters: [],
        directPresentationSettled: true,
        idlePresentationSettledByHandoff: new Map(),
      };
    }

    for (const group of this.frameGroups.values()) {
      group.contributions.length = 0;
    }
    const grouped = this.frameGroups;
    grouped.clear();

    for (const contribution of contributions) {
      const invalidReason = validateContribution(contribution);
      if (invalidReason) {
        return {
          ok: false,
          reason: invalidReason,
          owner: isParameterContributionOwner(contribution.owner)
            ? contribution.owner
            : "mixed",
        };
      }
      const existing = grouped.get(contribution.parameterIndex);
      if (existing) {
        if (existing.parameterIdRaw !== contribution.parameterIdRaw) {
          return {
            ok: false,
            reason: `parameter_mixer_parameter_identity_conflict:${existing.parameterIdRaw}:${contribution.parameterIdRaw}`,
            owner: resolveContributionOwner([
              ...existing.contributions,
              contribution,
            ]),
          };
        }
        existing.contributions.push(contribution);
        continue;
      }
      grouped.set(contribution.parameterIndex, {
        parameterIdRaw: contribution.parameterIdRaw,
        contributions: [contribution],
      });
    }

    const parameters: ResolvedParameterFrameEntry[] = [];
    const nextPresentations: typeof this.lastPresentations = new Map();
    const nextParameterSources = new Map<number, string>();
    const idlePresentationSettledByHandoff = new Map<string, boolean>();
    let directPresentationSettled = true;
    if (grouped.size !== this.parameterOrder.length || this.parameterOrder.some(index => !grouped.has(index))) {
      this.parameterOrder = Array.from(grouped.keys()).sort((a, b) => a - b);
    }
    for (const parameterIndex of this.parameterOrder) {
      const group = grouped.get(parameterIndex)!;
      const owner = resolveContributionOwner(group.contributions);
      const snapshot = baseSnapshots.get(parameterIndex);
      if (!snapshot) {
        return {
          ok: false,
          reason: `parameter_mixer_base_snapshot_missing:${group.parameterIdRaw}`,
          owner,
        };
      }
      if (!snapshot.writable) {
        return {
          ok: false,
          reason: `parameter_mixer_parameter_not_writable:${group.parameterIdRaw}`,
          owner,
        };
      }
      if (snapshot.parameterIdRaw !== group.parameterIdRaw) {
        return {
          ok: false,
          reason: `parameter_mixer_base_snapshot_identity_conflict:${snapshot.parameterIdRaw}:${group.parameterIdRaw}`,
          owner,
        };
      }
      const minValue = snapshot.minimumValue;
      const maxValue = snapshot.maximumValue;
      const baseValue = snapshot.baseValue;
      if (!Number.isFinite(minValue) || !Number.isFinite(maxValue) || minValue > maxValue) {
        return {
          ok: false,
          reason: `parameter_mixer_invalid_runtime_range:${group.parameterIdRaw}`,
          owner,
        };
      }
      if (!Number.isFinite(baseValue)) {
        return {
          ok: false,
          reason: `parameter_mixer_invalid_base_value:${group.parameterIdRaw}`,
          owner,
        };
      }

      let directOnlyTargetValue = baseValue;
      const resolvedContributions: ResolvedParameterContribution[] = [];
      const orderedContributions = group.contributions.sort((left, right) => {
        const priorityOrder = left.priority - right.priority;
        if (priorityOrder !== 0) {
          return priorityOrder;
        }
        const sourceOrder = left.source.localeCompare(right.source);
        return sourceOrder; // Stable sort retains insertion order for ties.
      });
      for (const contribution of orderedContributions) {
        if (contribution.owner === "lip_sync") continue;
        const resolvedValue = resolveContributionValue(directOnlyTargetValue, contribution);
        resolvedContributions.push({
          owner: contribution.owner,
          source: contribution.source,
          value: contribution.value,
          weight: contribution.weight,
          priority: contribution.priority,
          resolvedValue,
        });
        directOnlyTargetValue = resolvedValue;
      }
      // Lip sync is intentionally immediate; active response dynamics only
      // apply after all non-lip contributions have been synthesized.
      const presentationContributions = orderedContributions
        .filter((contribution) => contribution.owner !== "lip_sync"
          && contribution.presentation
          && (contribution.weight > 0 || contribution.presentation.retainAtZero));
      const presentationContribution = presentationContributions.length > 0
        ? presentationContributions[presentationContributions.length - 1]
        : undefined;
      const handoffKey = resolveParameterHandoffKey(orderedContributions, baseSource);
      let presentedValue = directOnlyTargetValue;
      if (presentationContribution?.presentation) {
        const node = presentationContribution.presentation.node;
        const previous = this.lastPresentations.get(parameterIndex);
        if (previous && previous.node !== node) {
          node.drivenOffset = previous.presentedValue - baseValue;
          node.velocity = previous.node.velocity;
          node.lastElapsedMs = null;
        } else {
          const previousFrame = this.lastParameterFrameStates.get(parameterIndex);
          if (previousFrame && previousFrame.source !== handoffKey) {
            node.drivenOffset = previousFrame.value - baseValue;
            node.velocity = previousFrame.velocity;
            node.lastElapsedMs = null;
          }
        }
        const presentation = resolveParameterPresentationFrame(
          presentationContribution.presentation.node,
          directOnlyTargetValue,
          baseValue,
          presentationContribution.presentation.elapsedMs,
          presentationContribution.presentation.timing,
        );
        presentedValue = presentation.drivenValue;
        nextPresentations.set(parameterIndex, {
          node,
          elapsedMs: presentationContribution.presentation.elapsedMs,
          presentedValue: clamp(presentedValue, minValue, maxValue),
        });
        if (presentationContribution.owner === "direct_plan") {
          directPresentationSettled &&= presentation.settled;
        } else if (presentationContribution.owner === "idle_motion") {
          const source = presentationContribution.handoffKey
            || `idle_motion:${presentationContribution.source}`;
          idlePresentationSettledByHandoff.set(
            source,
            (idlePresentationSettledByHandoff.get(source) ?? true)
              && presentation.settled,
          );
        }
      }
      nextParameterSources.set(parameterIndex, handoffKey);
      // Speech uses the opening still available above the displayed expression.
      let finalValue = presentedValue;
      for (const contribution of orderedContributions) {
        if (contribution.owner !== "lip_sync") continue;
        finalValue = resolveContributionValue(finalValue, contribution);
        resolvedContributions.push({ ...contribution, resolvedValue: finalValue });
      }
      const value = clamp(finalValue, minValue, maxValue);

      parameters.push({
        parameterId: snapshot.parameterId,
        parameterIdRaw: group.parameterIdRaw,
        parameterIndex,
        owner,
        baseValue,
        range: maxValue - minValue,
        unclampedValue: finalValue,
        value,
        clamped: value !== finalValue,
        contributions: resolvedContributions,
      });
    }

    this.lastPresentations = nextPresentations;
    this.frameParameterSources.clear();
    for (const [parameterIndex, source] of nextParameterSources) {
      this.frameParameterSources.set(parameterIndex, source);
    }
    return {
      ok: true,
      parameters,
      directPresentationSettled,
      idlePresentationSettledByHandoff,
    };
  }

  private collectDirectPlanContributions(
    planState: ActiveDirectParameterFrameState | null,
    getSpeechAudioGain: (axisId: string) => number,
    deltaTimeSeconds: number,
  ): DirectPlanContributionCollection {
    if (!planState) {
      return {
        contributions: [],
        failure: null,
        shouldLogFrame: false,
        elapsedMs: null,
        allBindingsActivated: false,
        nominalReleaseReached: false,
        releaseEligible: false,
        released: false,
      };
    }

    const clockElapsedMs = planState.playbackClockReader.getElapsedMs();
    const hasUsableClock = clockElapsedMs !== null && Number.isFinite(clockElapsedMs);
    // Follow the audio clock while it is usable, including pauses. Only after the
    // clock becomes unavailable do we advance from render time to finish the release.
    const elapsedMs = hasUsableClock
      ? Math.max(planState.presentationElapsedMs, clockElapsedMs)
      : planState.presentationElapsedMs
        + Math.max(0, deltaTimeSeconds) * 1000;
    planState.presentationElapsedMs = elapsedMs;

    const shouldLogFrame = planState.diagnosticFrameCount < 2;
    const contributions: ParameterContribution[] = [];
    let allBindingsActivated = true;
    for (const item of planState.semanticBindings) {
      if (planState.releaseStartedAtMs !== null
        && item.activationAtMs > planState.releaseStartedAtMs) continue;
      if (elapsedMs < item.activationAtMs) {
        allBindingsActivated = false;
        continue;
      }
      const rawFrameTargetValue = resolveDirectBindingTargetValue(
        item,
        elapsedMs,
        item.targetValue,
        getSpeechAudioGain,
      );
      contributions.push({
        parameterIdRaw: item.parameterIdRaw,
        parameterIndex: item.parameterIndex,
        owner: "direct_plan",
        source: `direct_plan:${item.axisId}`,
        handoffKey: `direct_plan:${planState.sourceId ?? item.axisId}`,
        value: rawFrameTargetValue,
        weight: item.weight * resolveParameterOwnershipWeight(
          elapsedMs,
          planState.timing,
          planState.releaseStartedAtMs,
        ),
        priority: PARAMETER_MIX_PRIORITY.directPlan,
        presentation: {
          node: item.presentation,
          elapsedMs: planState.presentationElapsedMs,
          timing: planState.timing,
          retainAtZero: planState.releaseStartedAtMs !== null,
        },
      });
    }

    return {
      contributions,
      failure: null,
      shouldLogFrame,
      elapsedMs,
      allBindingsActivated,
      nominalReleaseReached: elapsedMs >= Math.max(
        0,
        planState.timing.totalMs - Math.max(0, planState.timing.blendOutMs),
      ),
      releaseEligible: planState.releaseStartedAtMs !== null
        && elapsedMs >= planState.releaseStartedAtMs + Math.max(0, planState.timing.blendOutMs),
      released: false,
    };
  }

  private collectInteractionSwayContributions(
    sway: ActiveInteractionSwayState | null,
  ): { contributions: ParameterContribution[] } {
    if (!sway || sway.elapsedMs <= sway.delayMs) {
      return { contributions: [] };
    }
    const attackWeight = sway.attackMs <= 0
      ? 1
      : smoothstep((sway.elapsedMs - sway.delayMs) / sway.attackMs);
    return {
      contributions: sway.bindings.map((binding): ParameterContribution => ({
        parameterIdRaw: binding.parameterIdRaw,
        parameterIndex: binding.parameterIndex,
        owner: "interaction_sway",
        source: `interaction_sway:${binding.axisId}`,
        handoffKey: `interaction_sway:${sway.startedAtMs}:${binding.axisId}`,
        value: (sway.targetRatio >= 0
          ? interpolate(binding.neutralValue, binding.positiveValue, sway.targetRatio)
          : interpolate(binding.neutralValue, binding.negativeValue, -sway.targetRatio))
          - binding.neutralValue,
        weight: binding.weight * attackWeight,
        priority: PARAMETER_MIX_PRIORITY.interactionSway,
        operation: "offset",
        presentation: {
          node: binding.presentation,
          elapsedMs: sway.elapsedMs,
          timing: null,
        },
      })),
    };
  }

  private collectInteractionGazeContributions(
    gaze: ActiveInteractionGazeState | null,
  ): { contributions: ParameterContribution[] } {
    if (!gaze) {
      return { contributions: [] };
    }
    const contributions: ParameterContribution[] = [];
    for (const binding of gaze.bindings) {
      const elapsedMs = gaze.elapsedMs - (binding.onsetDelayMs ?? 0);
      if (elapsedMs < 0) continue;
      const component = binding.targetComponent ?? "horizontalRatio";
      const ratio = clamp(gaze.target[component], -1, 1);
      let value = ratio >= 0
        ? interpolate(binding.neutralValue, binding.positiveValue, ratio)
        : interpolate(binding.neutralValue, binding.negativeValue, -ratio);
      if (gaze.horizontalHeadFeedback && component === "horizontalRatio" && binding.parameterIdRaw === "ParamEyeBallX") {
        // Compensate in model space even when a profile reverses or rescales the eye axis.
        value = clamp(value - gaze.horizontalHeadFeedback.eyeOffset,
          Math.min(binding.negativeValue, binding.positiveValue, binding.neutralValue),
          Math.max(binding.negativeValue, binding.positiveValue, binding.neutralValue));
      }
      contributions.push({
        parameterIdRaw: binding.parameterIdRaw,
        parameterIndex: binding.parameterIndex,
        owner: "interaction_gaze",
        source: `interaction_gaze:${binding.axisId}`,
        handoffKey: `interaction_gaze:${gaze.startedAtMs}:${binding.axisId}`,
        value,
        weight: binding.weight,
        priority: PARAMETER_MIX_PRIORITY.interactionGaze,
        presentation: {
          node: binding.presentation,
          elapsedMs,
          timing: gaze.timing,
        },
      });
    }
    return { contributions };
  }

  private collectLipSyncContributions(
    input: ActiveParameterFrameInput,
    model: CubismModel,
  ): ParameterContribution[] | string {
    if (
      !Number.isFinite(input.lipSyncIntensity)
      || input.lipSyncIntensity < 0
      || input.lipSyncIntensity > 1
    ) {
      return "parameter_mixer_lip_sync_intensity_invalid";
    }
    if (!input.lipSyncEnabled || !input.lipSyncActive) {
      return [];
    }

    const contributions: ParameterContribution[] = [];
    for (let index = 0; index < input.lipSyncParameterIds.getSize(); index += 1) {
      const parameterId = input.lipSyncParameterIds.at(index);
      const parameterIdRaw = parameterId.getString().s;
      const parameterIndex = this.getLipSyncParameterIndex(model, parameterIdRaw, parameterId);
      if (!isParameterIndexWritable(model, parameterIndex)) {
        return `parameter_mixer_lip_sync_parameter_not_writable:${index}`;
      }
      const metadata = this.getLipSyncParameterMetadata(model, parameterIndex);
      if (!metadata) return `parameter_mixer_lip_sync_invalid_runtime_range:${parameterIdRaw}`;
      contributions.push({
        parameterIdRaw: metadata.parameterIdRaw,
        parameterIndex,
        owner: "lip_sync",
        source: "lip_sync",
        value: metadata.maximumValue,
        weight: input.lipSyncIntensity,
        priority: PARAMETER_MIX_PRIORITY.lipSync,
      });
    }
    const shape = (id: string, weight: number) => {
      if (weight < 0.005 || contributions.some(item => item.parameterIdRaw === id)) return;
      const parameterId = CubismFramework.getIdManager().getId(id);
      const index = this.getLipSyncParameterIndex(model, id, parameterId);
      if (!isParameterIndexWritable(model, index)) return;
      const metadata = this.getLipSyncParameterMetadata(model, index);
      if (!metadata) return;
      contributions.push({
        parameterIdRaw: metadata.parameterIdRaw, parameterIndex: index,
        owner: "lip_sync", source: "vowel_shape", value: metadata.maximumValue,
        weight, priority: PARAMETER_MIX_PRIORITY.lipSync,
      });
    };
    shape("ParamMouthFunnel", input.mouthRound ?? 0);
    shape("ParamMouthPunkerWiden", input.mouthWide ?? 0);
    return contributions;
  }

  private getLipSyncParameterIndex(
    model: CubismModel,
    parameterIdRaw: string,
    parameterId: CubismIdHandle,
  ): number {
    let indicesById = this.lipSyncParameterIndices.get(model);
    if (!indicesById) {
      indicesById = new Map();
      this.lipSyncParameterIndices.set(model, indicesById);
    }
    const cached = indicesById.get(parameterIdRaw);
    if (cached !== undefined) return cached;
    const parameterIndex = model.getParameterIndex(parameterId);
    indicesById.set(parameterIdRaw, parameterIndex);
    return parameterIndex;
  }

  private getLipSyncParameterMetadata(
    model: CubismModel,
    parameterIndex: number,
  ): {
    parameterIdRaw: string;
    minimumValue: number;
    defaultValue: number;
    maximumValue: number;
  } | null {
    let metadataByIndex = this.lipSyncParameterMetadata.get(model);
    if (!metadataByIndex) {
      metadataByIndex = new Map();
      this.lipSyncParameterMetadata.set(model, metadataByIndex);
    }
    const cached = metadataByIndex.get(parameterIndex);
    if (cached) return cached;
    const parameterIdRaw = model.getParameterId(parameterIndex).getString().s;
    const metadata = {
      parameterIdRaw,
      minimumValue: model.getParameterMinimumValue(parameterIndex),
      defaultValue: model.getParameterDefaultValue(parameterIndex),
      maximumValue: model.getParameterMaximumValue(parameterIndex),
    };
    if (
      !Number.isFinite(metadata.minimumValue)
      || !Number.isFinite(metadata.defaultValue)
      || !Number.isFinite(metadata.maximumValue)
      || metadata.minimumValue > metadata.defaultValue
      || metadata.defaultValue >= metadata.maximumValue
    ) {
      return null;
    }
    metadataByIndex.set(parameterIndex, metadata);
    return metadata;
  }

  private captureParameterBaseSnapshots(
    model: CubismModel,
    contributions: readonly ParameterContribution[],
    motionResourceFrame?: MotionResourceParameterFrame,
  ): ReadonlyMap<number, ParameterBaseSnapshot> {
    if (contributions.length === 0) {
      return EMPTY_PARAMETER_BASE_SNAPSHOTS;
    }

    const snapshots = new Map<number, ParameterBaseSnapshot>();
    for (const { parameterIndex } of contributions) {
      if (snapshots.has(parameterIndex)) {
        continue;
      }
      if (!isParameterIndexWritable(model, parameterIndex)) {
        snapshots.set(parameterIndex, { writable: false });
        continue;
      }
      const parameterId = model.getParameterId(parameterIndex);
      const motionBaseValue = motionResourceFrame?.baseValues[parameterIndex];
      snapshots.set(parameterIndex, {
        parameterId,
        parameterIdRaw: parameterId.getString().s,
        writable: true,
        baseValue: motionBaseValue ?? model.getParameterValueByIndex(parameterIndex),
        minimumValue: model.getParameterMinimumValue(parameterIndex),
        maximumValue: model.getParameterMaximumValue(parameterIndex),
      });
    }
    return snapshots;
  }

  private collectMotionResourceContributions(
    frame: MotionResourceParameterFrame | undefined,
    model: CubismModel,
  ): ParameterContribution[] | string {
    if (!frame) return [];
    const parameterCount = model.getParameterCount();
    if (
      !frame.source.trim()
      || frame.baseValues.length !== parameterCount
      || frame.targetValues.length !== parameterCount
    ) {
      return "parameter_mixer_motion_resource_frame_invalid";
    }

    const contributions: ParameterContribution[] = [];
    for (let parameterIndex = 0; parameterIndex < parameterCount; parameterIndex += 1) {
      const baseValue = frame.baseValues[parameterIndex];
      const targetValue = frame.targetValues[parameterIndex];
      if (!Number.isFinite(baseValue) || !Number.isFinite(targetValue)) {
        return `parameter_mixer_motion_resource_value_invalid:${parameterIndex}`;
      }
      if (baseValue === targetValue) continue;
      const parameterIdRaw = model.getParameterId(parameterIndex).getString().s;
      contributions.push({
        parameterIdRaw,
        parameterIndex,
        owner: "motion_resource",
        source: frame.source,
        handoffKey: frame.source,
        value: targetValue,
        weight: 1,
        priority: PARAMETER_MIX_PRIORITY.motionResource,
      });
    }
    return contributions;
  }
}

function resolveDirectBindingTargetValue(
  item: DirectSemanticParameterBinding,
  elapsedMs: number,
  fallbackTargetValue: number,
  getSpeechAudioGain: (axisId: string) => number,
): number {
  const sequenceTargetValue = resolveParameterPresentationTrack(
    item.keyframes,
    elapsedMs,
    fallbackTargetValue,
  );
  if (item.modulationAmplitude <= 0) {
    return sequenceTargetValue;
  }

  const gestureValue = resolveParameterPresentationTrack(
    item.modulationPoints,
    Math.max(0, elapsedMs - item.modulationDelayMs),
    0,
  );
  return sequenceTargetValue
    + gestureValue
      * item.modulationAmplitude
      * item.modulationDirection
      * getSpeechAudioGain(item.axisId);
}

function isParameterIndexWritable(model: CubismModel, parameterIndex: number): boolean {
  return parameterIndex >= 0 && parameterIndex < model.getParameterCount();
}

function resolveContributionOwner(
  contributions: readonly Pick<ParameterContribution, "owner">[],
): ParameterFrameOwner {
  let owner: ParameterContributionOwner | null = null;
  for (const contribution of contributions) {
    if (!isParameterContributionOwner(contribution.owner)) {
      continue;
    }
    if (owner !== null && owner !== contribution.owner) {
      return "mixed";
    }
    owner = contribution.owner;
  }
  return owner ?? "mixed";
}

function validateContribution(
  contribution: ParameterContribution,
): string | null {
  if (typeof contribution.parameterIdRaw !== "string" || !contribution.parameterIdRaw.trim()) {
    return `parameter_mixer_parameter_id_missing:${contribution.parameterIndex}`;
  }
  if (!Number.isInteger(contribution.parameterIndex) || contribution.parameterIndex < 0) {
    return `parameter_mixer_invalid_parameter_index:${contribution.parameterIdRaw}`;
  }
  if (!isParameterContributionOwner(contribution.owner)) {
    return `parameter_mixer_owner_invalid:${contribution.parameterIdRaw}`;
  }
  if (typeof contribution.source !== "string" || !contribution.source.trim()) {
    return `parameter_mixer_source_missing:${contribution.parameterIdRaw}`;
  }
  if (!Number.isFinite(contribution.value) || !Number.isFinite(contribution.weight)) {
    return `parameter_mixer_non_finite_contribution:${contribution.parameterIdRaw}:${contribution.source}`;
  }
  if (!Number.isFinite(contribution.priority)) {
    return `parameter_mixer_invalid_priority:${contribution.parameterIdRaw}:${contribution.source}`;
  }
  if (
    contribution.operation !== undefined
    && contribution.operation !== "blend"
    && contribution.operation !== "offset"
    && contribution.operation !== "multiply"
  ) {
    return `parameter_mixer_invalid_operation:${contribution.parameterIdRaw}:${contribution.source}`;
  }
  if (contribution.weight < 0 || contribution.weight > 1) {
    return `parameter_mixer_invalid_weight:${contribution.parameterIdRaw}:${contribution.source}`;
  }
  return null;
}

function isParameterContributionOwner(
  owner: unknown,
): owner is ParameterContributionOwner {
  return owner === "motion_resource"
    || owner === "idle_motion"
    || owner === "speech_posture"
    || owner === "pose_release"
    || owner === "interaction_sway"
    || owner === "interaction_gaze"
    || owner === "body_motion"
    || owner === "direct_plan"
    || owner === "lip_sync"
    || owner === "drag"
    || owner === "speech_gaze"
    || owner === "automatic_blink"
    || owner === "expression"
    || owner === "breath";
}

function resolveParameterHandoffKey(
  contributions: readonly ParameterContribution[],
  baseSource: string,
): string {
  let source = baseSource;
  for (const contribution of contributions) {
    if (
      contribution.weight <= 0
      || (contribution.owner !== "motion_resource"
        && contribution.owner !== "idle_motion"
        && contribution.owner !== "direct_plan"
        && contribution.owner !== "speech_posture"
        && contribution.owner !== "interaction_sway"
        && contribution.owner !== "interaction_gaze"
        && contribution.owner !== "body_motion")
    ) {
      continue;
    }
    source = contribution.handoffKey
      || `${contribution.owner}:${contribution.source}`;
  }
  return source === baseSource ? baseSource : `${baseSource}|${source}`;
}

function resolveContributionValue(
  currentValue: number,
  contribution: ParameterContribution,
): number {
  if (contribution.operation === "offset") {
    return currentValue + contribution.value * contribution.weight;
  }
  if (contribution.operation === "multiply") {
    const factor = 1 + (contribution.value - 1) * contribution.weight;
    return currentValue * factor;
  }
  return currentValue * (1 - contribution.weight)
    + contribution.value * contribution.weight;
}

function clamp(value: number, minValue: number, maxValue: number): number {
  return Math.max(minValue, Math.min(maxValue, value));
}

function interpolate(start: number, end: number, progress: number): number {
  return start + (end - start) * Math.max(0, Math.min(1, progress));
}

function resolveParameterOwnershipWeight(
  elapsedMs: number,
  timing: DirectParameterExecutionPlan["timing"],
  releaseStartedAtMs: number | null,
): number {
  const blendOutMs = Math.max(0, timing.blendOutMs);
  if (releaseStartedAtMs === null || elapsedMs < releaseStartedAtMs) {
    return 1;
  }
  if (
    blendOutMs === 0
    || elapsedMs >= releaseStartedAtMs + blendOutMs
  ) {
    return 0;
  }
  return smoothstep(1 - (elapsedMs - releaseStartedAtMs) / blendOutMs);
}

function smoothstep(value: number): number {
  const x = Math.max(0, Math.min(1, value));
  return x * x * (3 - 2 * x);
}
