import { Quaternion } from "@babylonjs/core/Maths/math.vector";
import type { IMmdRuntimeLinkedBone } from "babylon-mmd/esm/Runtime/IMmdRuntimeLinkedBone";
import type { PmxIdlePreferences } from "./pmxIdlePreferences";
import type { PmxIdleProfile } from "./pmxIdleProfile";
import type { PmxActionState } from "./pmxActionDirector";

const TAU = Math.PI * 2;

const IDLE_AMPLITUDE = {
  quiet: {
    rootBreath: 0.045,
    spinePitch: 0.024,
    pelvisRoll: 0.008,
    spineRoll: 0.008,
    headYaw: 0.018,
    headRoll: 0.008,
  },
  natural: {
    rootBreath: 0.062,
    spinePitch: 0.038,
    pelvisRoll: 0.046,
    spineRoll: 0.024,
    headYaw: 0.105,
    headRoll: 0.03,
  },
} as const;

const BLINK_CLOSE_SECONDS = 0.075;
const BLINK_HOLD_SECONDS = 0.055;
const BLINK_OPEN_SECONDS = 0.11;
const BLINK_DOUBLE_GAP_SECONDS = 0.085;
const BLINK_INTERVAL_MIN_SECONDS = 3.1;
const BLINK_INTERVAL_MAX_SECONDS = 6.4;
const BLINK_INITIAL_MIN_SECONDS = 2.2;
const BLINK_INITIAL_MAX_SECONDS = 4.6;

type BlinkPhase = "idle" | "closing" | "closed" | "opening" | "double_gap";

interface RotationChannels {
  bone: IMmdRuntimeLinkedBone;
  rest: Quaternion;
  idleYaw: number;
  idlePitch: number;
  idleRoll: number;
  gazeYaw: number;
  gazePitch: number;
  gazeRoll: number;
  actionYaw: number;
  actionPitch: number;
  actionRoll: number;
}

export interface PmxGazeTarget {
  horizontal: number;
  vertical: number;
  strength?: number;
}

export interface PmxMouthSignal {
  intensity: number;
  mouthRound: number;
  mouthWide: number;
}

export interface PmxExpressionState {
  smile?: number;
  winkLeft?: number;
  winkRight?: number;
  mouthCornerUp?: number;
  mouthCornerDown?: number;
}

export interface PmxDragMotion {
  horizontal: number;
  vertical: number;
  speed: number;
}

interface PmxActionModel {
  runtimeBones: readonly {
    name: string;
    linkedBone: IMmdRuntimeLinkedBone;
  }[];
  morph: {
    morphs: readonly { name: string }[];
    getMorphWeightFromIndex(index: number): number;
    setMorphWeightFromIndex(index: number, weight: number): void;
  };
}

/** Owns PMX local presentation channels and their single pose submission. */
export class PmxActionRuntime {
  private readonly root: IMmdRuntimeLinkedBone | undefined;
  private readonly rootPosition: IMmdRuntimeLinkedBone["position"] | undefined;
  private readonly pelvis: RotationChannels | undefined;
  private readonly spine: RotationChannels | undefined;
  private readonly neck: RotationChannels | undefined;
  private readonly head: RotationChannels | undefined;
  private readonly morphs = new Map<string, { index: number; rest: number }>();
  private readonly rotations: RotationChannels[] = [];
  private readonly offset = new Quaternion();
  private readonly output = new Quaternion();
  private startedAt: number | null = null;
  private actionStartedAt: number | null = null;
  private blend = 0;
  private naturalBlend = 0;
  private lastFrameAt = 0;
  private gazeHorizontal = 0;
  private gazeVertical = 0;
  private gazeStrength = 0;
  private targetGaze: PmxGazeTarget | null = null;
  private actionState: PmxActionState = "idle";
  private targetMouth: PmxMouthSignal | null = null;
  private targetExpression: PmxExpressionState = {};
  private mouthIntensity = 0;
  private mouthRound = 0;
  private mouthWide = 0;
  private blinkPhase: BlinkPhase = "idle";
  private blinkPhaseStartedAt = 0;
  private blinkNextAt = Number.NaN;
  private blinkDoublePending = false;
  private blinkBlend = 0;
  private dragHorizontal = 0;
  private dragVertical = 0;
  private dragSpeed = 0;
  private targetDragHorizontal = 0;
  private targetDragVertical = 0;
  private targetDragSpeed = 0;
  private expression: Required<PmxExpressionState> = {
    smile: 0,
    winkLeft: 0,
    winkRight: 0,
    mouthCornerUp: 0,
    mouthCornerDown: 0,
  };

  constructor(private readonly model: PmxActionModel, profile: PmxIdleProfile) {
    const { targets } = profile;
    const bindBone = (target: typeof targets.head): IMmdRuntimeLinkedBone | undefined => {
      if (!target) return undefined;
      const runtimeBone = model.runtimeBones[target.index];
      if (runtimeBone?.name !== target.name) {
        throw new Error(`pmx_idle_bone_mismatch:${target.name}`);
      }
      return runtimeBone.linkedBone;
    };
    const bindRotation = (bone: IMmdRuntimeLinkedBone | undefined): RotationChannels | undefined => {
      if (!bone) return undefined;
      const existing = this.rotations.find((rotation) => rotation.bone === bone);
      if (existing) return existing;
      const rotation = {
        bone,
        rest: bone.rotationQuaternion.clone(),
        idleYaw: 0,
        idlePitch: 0,
        idleRoll: 0,
        gazeYaw: 0,
        gazePitch: 0,
        gazeRoll: 0,
        actionYaw: 0,
        actionPitch: 0,
        actionRoll: 0,
      };
      this.rotations.push(rotation);
      return rotation;
    };
    this.root = bindBone(targets.root);
    this.rootPosition = this.root?.position.clone();
    this.pelvis = bindRotation(bindBone(targets.pelvis));
    this.spine = bindRotation(bindBone(targets.spine));
    this.neck = bindRotation(bindBone(targets.neck));
    this.head = bindRotation(bindBone(targets.head));
    for (const role of [
      "blink",
      "viseme_a",
      "viseme_e",
      "viseme_i",
      "viseme_o",
      "viseme_u",
      "smile",
      "wink_left",
      "wink_right",
      "mouth_corner_up",
      "mouth_corner_down",
    ] as const) {
      const target = targets[role];
      if (!target) continue;
      if (model.morph.morphs[target.index]?.name !== target.name) {
        throw new Error(`pmx_idle_morph_mismatch:${target.name}`);
      }
      this.morphs.set(role, {
        index: target.index,
        rest: model.morph.getMorphWeightFromIndex(target.index),
      });
    }
    if (!this.root && this.rotations.length === 0 && this.morphs.size === 0) {
      throw new Error("pmx_idle_profile_has_no_channels");
    }
  }

  setGazeTarget(target: PmxGazeTarget | null): void {
    this.targetGaze = target
      ? {
        horizontal: clamp(target.horizontal, -1, 1),
        vertical: clamp(target.vertical, -1, 1),
        strength: clamp(target.strength ?? 1, 0, 1),
      }
      : null;
  }

  setActionState(state: PmxActionState, now = performance.now()): void {
    if (this.actionState === state) return;
    this.actionState = state;
    this.actionStartedAt = now;
  }

  setDragMotion(motion: PmxDragMotion | null): void {
    this.targetDragHorizontal = clamp(motion?.horizontal ?? 0, -1, 1);
    this.targetDragVertical = clamp(motion?.vertical ?? 0, -1, 1);
    this.targetDragSpeed = clamp(motion?.speed ?? 0, 0, 1);
  }

  setMouthSignal(signal: PmxMouthSignal | null): void {
    this.targetMouth = signal
      ? {
        intensity: clamp(signal.intensity, 0, 1),
        mouthRound: clamp(signal.mouthRound, 0, 1),
        mouthWide: clamp(signal.mouthWide, 0, 1),
      }
      : null;
  }

  setExpression(state: PmxExpressionState | null): void {
    this.targetExpression = state
      ? {
        smile: clamp(state.smile ?? 0, 0, 1),
        winkLeft: clamp(state.winkLeft ?? 0, 0, 1),
        winkRight: clamp(state.winkRight ?? 0, 0, 1),
        mouthCornerUp: clamp(state.mouthCornerUp ?? 0, 0, 1),
        mouthCornerDown: clamp(state.mouthCornerDown ?? 0, 0, 1),
      }
      : {};
  }

  update(now: number, preferences: PmxIdlePreferences, idleEnabled = true): void {
    if (this.startedAt === null) {
      this.startedAt = now;
      this.lastFrameAt = now;
      this.blinkNextAt = randomBetween(
        BLINK_INITIAL_MIN_SECONDS,
        BLINK_INITIAL_MAX_SECONDS,
      );
    }
    const seconds = (now - this.startedAt) / 1000;
    const delta = Math.min(now - this.lastFrameAt, 50);
    this.lastFrameAt = now;
    const mix = Math.min(1, delta / 160);
    const actionElapsed = this.actionStartedAt === null
      ? 0
      : Math.max(0, (now - this.actionStartedAt) / 1000);
    const dragMix = Math.min(1, delta / 90);
    this.dragHorizontal += (this.targetDragHorizontal - this.dragHorizontal) * dragMix;
    this.dragVertical += (this.targetDragVertical - this.dragVertical) * dragMix;
    this.dragSpeed += (this.targetDragSpeed - this.dragSpeed) * dragMix;
    const actionAllowsIdle = this.actionState === "idle"
      || this.actionState === "gaze"
      || this.actionState === "speaking";
    const effectiveIdleEnabled = idleEnabled && actionAllowsIdle;
    const idleStrength = effectiveIdleEnabled ? preferences.strength : 0;
    this.blend += (idleStrength - this.blend) * mix;
    this.naturalBlend += (
      (effectiveIdleEnabled && preferences.style === "natural" ? 1 : 0) - this.naturalBlend
    ) * mix;
    const gazeMix = Math.min(1, delta / 120);
    const targetGaze = this.targetGaze;
    this.gazeHorizontal += (
      (targetGaze?.horizontal ?? 0) - this.gazeHorizontal
    ) * gazeMix;
    this.gazeVertical += (
      (targetGaze?.vertical ?? 0) - this.gazeVertical
    ) * gazeMix;
    this.gazeStrength += (
      (targetGaze?.strength ?? 0) - this.gazeStrength
    ) * gazeMix;
    const mouth = this.targetMouth;
    this.mouthIntensity += ((mouth?.intensity ?? 0) - this.mouthIntensity) * gazeMix;
    this.mouthRound += ((mouth?.mouthRound ?? 0) - this.mouthRound) * gazeMix;
    this.mouthWide += ((mouth?.mouthWide ?? 0) - this.mouthWide) * gazeMix;
    for (const key of Object.keys(this.expression) as Array<keyof PmxExpressionState>) {
      this.expression[key] += (
        (this.targetExpression[key] ?? 0) - this.expression[key]
      ) * gazeMix;
    }

    const breath = (1 - Math.cos(seconds * TAU / 4.4)) / 2;
    const sway = Math.sin(seconds * TAU / 11) * this.naturalBlend;
    const look = Math.sin(seconds * TAU / 8) * this.naturalBlend;
    const style = this.naturalBlend;
    const amplitude = (key: keyof typeof IDLE_AMPLITUDE.quiet): number =>
      IDLE_AMPLITUDE.quiet[key]
      + (IDLE_AMPLITUDE.natural[key] - IDLE_AMPLITUDE.quiet[key]) * style;
    if (this.root && this.rootPosition) {
      this.root.position.y = this.rootPosition.y + breath * amplitude("rootBreath") * this.blend;
    }
    for (const rotation of this.rotations) {
      rotation.idleYaw = rotation.idlePitch = rotation.idleRoll = 0;
      rotation.gazeYaw = rotation.gazePitch = rotation.gazeRoll = 0;
      rotation.actionYaw = rotation.actionPitch = rotation.actionRoll = 0;
    }
    if (this.pelvis) this.pelvis.idleRoll += sway * amplitude("pelvisRoll");
    if (this.spine) {
      this.spine.idlePitch += breath * amplitude("spinePitch");
      this.spine.idleRoll -= sway * amplitude("spineRoll");
    }
    if (this.head) {
      this.head.idleYaw += look * amplitude("headYaw");
      this.head.idleRoll += sway * amplitude("headRoll");
    }
    this.applyInteractionMotion(actionElapsed);
    const gazeYaw = this.gazeHorizontal * this.gazeStrength * 0.3;
    const gazePitch = -this.gazeVertical * this.gazeStrength * 0.2;
    if (this.neck) {
      this.neck.gazeYaw += gazeYaw * 0.35;
      this.neck.gazePitch += gazePitch * 0.35;
    }
    if (this.head) {
      this.head.gazeYaw += gazeYaw * 0.65;
      this.head.gazePitch += gazePitch * 0.65;
    }
    for (const rotation of this.rotations) {
      Quaternion.RotationYawPitchRollToRef(
        rotation.idleYaw * this.blend + rotation.gazeYaw + rotation.actionYaw,
        rotation.idlePitch * this.blend + rotation.gazePitch + rotation.actionPitch,
        rotation.idleRoll * this.blend + rotation.gazeRoll + rotation.actionRoll,
        this.offset,
      );
      rotation.rest.multiplyToRef(this.offset, this.output);
      rotation.bone.rotationQuaternion.copyFrom(this.output);
    }
    const blink = this.morphs.get("blink");
    if (blink) {
      const blinkTarget = effectiveIdleEnabled ? 1 : 0;
      this.blinkBlend += (blinkTarget - this.blinkBlend) * Math.min(1, delta / 180);
      this.writeMorph("blink", this.sampleBlink(seconds, effectiveIdleEnabled) * this.blinkBlend);
    }
    this.writeMorph("smile", this.expression.smile);
    this.writeMorph("wink_left", this.expression.winkLeft);
    this.writeMorph("wink_right", this.expression.winkRight);
    this.writeMorph("mouth_corner_up", this.expression.mouthCornerUp);
    this.writeMorph("mouth_corner_down", this.expression.mouthCornerDown);
    const mouthOpen = this.mouthIntensity;
    this.writeMorph("viseme_a", mouthOpen * (0.45 + this.mouthWide * 0.55));
    this.writeMorph("viseme_e", mouthOpen * this.mouthWide * 0.7);
    this.writeMorph("viseme_i", mouthOpen * this.mouthWide * 0.45);
    this.writeMorph("viseme_o", mouthOpen * (0.25 + this.mouthRound * 0.75));
    this.writeMorph("viseme_u", mouthOpen * this.mouthRound * 0.55);
  }

  stop(): void {
    this.startedAt = null;
    this.actionStartedAt = null;
    this.blend = this.naturalBlend = 0;
    if (this.root && this.rootPosition) this.root.position.copyFrom(this.rootPosition);
    for (const { bone, rest } of this.rotations) {
      bone.rotationQuaternion.copyFrom(rest);
    }
    this.targetGaze = null;
    this.actionState = "idle";
    this.targetMouth = null;
    this.targetExpression = {};
    this.gazeHorizontal = this.gazeVertical = this.gazeStrength = 0;
    this.mouthIntensity = this.mouthRound = this.mouthWide = 0;
    this.blinkPhase = "idle";
    this.blinkPhaseStartedAt = 0;
    this.blinkNextAt = Number.NaN;
    this.blinkDoublePending = false;
    this.blinkBlend = 0;
    this.dragHorizontal = 0;
    this.dragVertical = 0;
    this.dragSpeed = 0;
    this.targetDragHorizontal = 0;
    this.targetDragVertical = 0;
    this.targetDragSpeed = 0;
    this.expression = {
      smile: 0,
      winkLeft: 0,
      winkRight: 0,
      mouthCornerUp: 0,
      mouthCornerDown: 0,
    };
    for (const [role, channel] of this.morphs) {
      this.model.morph.setMorphWeightFromIndex(channel.index, channel.rest);
    }
  }

  private sampleBlink(seconds: number, enabled: boolean): number {
    if (!enabled) {
      this.blinkPhase = "idle";
      this.blinkNextAt = seconds + randomBetween(
        BLINK_INTERVAL_MIN_SECONDS,
        BLINK_INTERVAL_MAX_SECONDS,
      );
      return 0;
    }
    if (!Number.isFinite(this.blinkNextAt)) {
      this.blinkNextAt = seconds + randomBetween(
        BLINK_INITIAL_MIN_SECONDS,
        BLINK_INITIAL_MAX_SECONDS,
      );
    }

    for (let transition = 0; transition < 8; transition += 1) {
      if (this.blinkPhase === "idle") {
        if (seconds < this.blinkNextAt) return 0;
        this.blinkPhase = "closing";
        this.blinkPhaseStartedAt = this.blinkNextAt;
        this.blinkDoublePending = Math.random() < 0.14;
        continue;
      }

      const elapsed = seconds - this.blinkPhaseStartedAt;
      if (this.blinkPhase === "closing") {
        if (elapsed < BLINK_CLOSE_SECONDS) {
          return smoothStep(elapsed / BLINK_CLOSE_SECONDS);
        }
        this.blinkPhase = "closed";
        this.blinkPhaseStartedAt += BLINK_CLOSE_SECONDS;
        continue;
      }
      if (this.blinkPhase === "closed") {
        if (elapsed < BLINK_HOLD_SECONDS) return 1;
        this.blinkPhase = "opening";
        this.blinkPhaseStartedAt += BLINK_HOLD_SECONDS;
        continue;
      }
      if (this.blinkPhase === "opening") {
        if (elapsed < BLINK_OPEN_SECONDS) {
          return 1 - smoothStep(elapsed / BLINK_OPEN_SECONDS);
        }
        this.blinkPhaseStartedAt += BLINK_OPEN_SECONDS;
        if (this.blinkDoublePending) {
          this.blinkDoublePending = false;
          this.blinkPhase = "double_gap";
          continue;
        }
        this.finishBlink(seconds);
        return 0;
      }
      if (elapsed < BLINK_DOUBLE_GAP_SECONDS) return 0;
      this.blinkPhaseStartedAt += BLINK_DOUBLE_GAP_SECONDS;
      this.blinkPhase = "closing";
    }
    return 0;
  }

  private finishBlink(seconds: number): void {
    this.blinkPhase = "idle";
    this.blinkNextAt = seconds + randomBetween(
      BLINK_INTERVAL_MIN_SECONDS,
      BLINK_INTERVAL_MAX_SECONDS,
    );
  }

  private applyInteractionMotion(actionElapsed: number): void {
    if (this.actionState === "touch") {
      const progress = Math.min(1, actionElapsed / 0.34);
      const pulse = Math.sin(progress * Math.PI);
      if (this.spine) this.spine.actionPitch -= pulse * 0.022;
      if (this.head) {
        this.head.actionPitch -= pulse * 0.018;
        this.head.actionRoll += pulse * 0.014;
      }
      return;
    }

    if (this.actionState === "drag") {
      this.applyDragPose(1);
      return;
    }

    if (this.actionState === "speaking") {
      const speech = this.mouthIntensity;
      if (speech > 0.02) {
        const pulse = Math.sin(actionElapsed * TAU * 2.2) * speech;
        if (this.pelvis) this.pelvis.actionRoll += pulse * 0.012;
        if (this.spine) this.spine.actionPitch += pulse * 0.01;
        if (this.head) this.head.actionRoll += pulse * 0.008;
      }
      return;
    }

    if (this.actionState === "release") {
      const settle = Math.exp(-actionElapsed * 8);
      const spring = Math.sin(actionElapsed * TAU * 3.2) * settle;
      this.applyDragPose(settle);
      if (this.spine) this.spine.actionRoll += spring * 0.014;
      if (this.head) this.head.actionRoll += spring * 0.01;
    }
  }

  private applyDragPose(weight: number): void {
    const horizontal = this.dragHorizontal * weight;
    const vertical = this.dragVertical * weight;
    const speed = this.dragSpeed * weight;
    if (this.pelvis) this.pelvis.actionRoll += horizontal * 0.11;
    if (this.spine) {
      this.spine.actionRoll += horizontal * 0.17;
      this.spine.actionPitch -= vertical * 0.08;
    }
    if (this.head) {
      this.head.actionYaw += horizontal * 0.06;
      this.head.actionPitch -= vertical * 0.045;
      this.head.actionRoll += horizontal * speed * 0.025;
    }
  }

  private writeMorph(role: string, amount: number): void {
    const channel = this.morphs.get(role);
    if (!channel) return;
    const weight = channel.rest + (1 - channel.rest) * clamp(amount, 0, 1);
    this.model.morph.setMorphWeightFromIndex(channel.index, weight);
  }
}

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.max(minimum, Math.min(maximum, Number.isFinite(value) ? value : minimum));
}

function smoothStep(value: number): number {
  const normalized = clamp(value, 0, 1);
  return normalized * normalized * (3 - 2 * normalized);
}

function randomBetween(minimum: number, maximum: number): number {
  return minimum + Math.random() * (maximum - minimum);
}
