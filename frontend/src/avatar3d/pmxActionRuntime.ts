import { Quaternion } from "@babylonjs/core/Maths/math.vector";
import type { IMmdRuntimeLinkedBone } from "babylon-mmd/esm/Runtime/IMmdRuntimeLinkedBone";
import type { PmxIdlePreferences } from "./pmxIdlePreferences";
import type { PmxIdleProfile } from "./pmxIdleProfile";

const TAU = Math.PI * 2;

interface IdleRotation {
  bone: IMmdRuntimeLinkedBone;
  rest: Quaternion;
  yaw: number;
  pitch: number;
  roll: number;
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

/** Owns only the pose contributions of PMX local idle. */
export class PmxActionRuntime {
  private readonly root: IMmdRuntimeLinkedBone | undefined;
  private readonly rootPosition: IMmdRuntimeLinkedBone["position"] | undefined;
  private readonly pelvis: IdleRotation | undefined;
  private readonly spine: IdleRotation | undefined;
  private readonly head: IdleRotation | undefined;
  private readonly blink: number | undefined;
  private readonly blinkRest: number;
  private readonly rotations: IdleRotation[] = [];
  private readonly offset = new Quaternion();
  private readonly output = new Quaternion();
  private startedAt: number | null = null;
  private blend = 0;
  private naturalBlend = 0;
  private lastFrameAt = 0;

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
    const bindRotation = (bone: IMmdRuntimeLinkedBone | undefined): IdleRotation | undefined => {
      if (!bone) return undefined;
      const existing = this.rotations.find((rotation) => rotation.bone === bone);
      if (existing) return existing;
      const rotation = { bone, rest: bone.rotationQuaternion.clone(), yaw: 0, pitch: 0, roll: 0 };
      this.rotations.push(rotation);
      return rotation;
    };
    this.root = bindBone(targets.root);
    this.rootPosition = this.root?.position.clone();
    this.pelvis = bindRotation(bindBone(targets.pelvis));
    this.spine = bindRotation(bindBone(targets.spine));
    this.head = bindRotation(bindBone(targets.head));
    this.blink = targets.blink?.index;
    if (targets.blink && model.morph.morphs[targets.blink.index]?.name !== targets.blink.name) {
      throw new Error(`pmx_idle_morph_mismatch:${targets.blink.name}`);
    }
    this.blinkRest = this.blink === undefined ? 0 : model.morph.getMorphWeightFromIndex(this.blink);
    if (!this.root && this.rotations.length === 0 && this.blink === undefined) {
      throw new Error("pmx_idle_profile_has_no_channels");
    }
  }

  update(now: number, preferences: PmxIdlePreferences): void {
    if (this.startedAt === null) {
      this.startedAt = now;
      this.lastFrameAt = now;
    }
    const seconds = (now - this.startedAt) / 1000;
    const delta = Math.min(now - this.lastFrameAt, 50);
    this.lastFrameAt = now;
    const mix = Math.min(1, delta / 160);
    this.blend += (preferences.strength - this.blend) * mix;
    this.naturalBlend += ((preferences.style === "natural" ? 1 : 0) - this.naturalBlend) * mix;

    const breath = (1 - Math.cos(seconds * TAU / 4.4)) / 2;
    const sway = Math.sin(seconds * TAU / 11) * this.naturalBlend;
    const look = Math.sin(seconds * TAU / 8) * this.naturalBlend;
    if (this.root && this.rootPosition) {
      this.root.position.y = this.rootPosition.y + breath * 0.035 * this.blend;
    }
    for (const rotation of this.rotations) {
      rotation.yaw = rotation.pitch = rotation.roll = 0;
    }
    if (this.pelvis) this.pelvis.roll += sway * 0.025;
    if (this.spine) {
      this.spine.pitch += breath * 0.022;
      this.spine.roll -= sway * 0.012;
    }
    if (this.head) {
      this.head.yaw += look * 0.06;
      this.head.roll += sway * 0.018;
    }
    for (const { bone, rest, yaw, pitch, roll } of this.rotations) {
      Quaternion.RotationYawPitchRollToRef(
        yaw * this.blend, pitch * this.blend, roll * this.blend, this.offset,
      );
      rest.multiplyToRef(this.offset, this.output);
      bone.rotationQuaternion.copyFrom(this.output);
    }
    if (this.blink !== undefined) {
      const phase = seconds % 5.3;
      const blink = Math.max(0, 1 - Math.abs(phase - 3.8) / 0.11);
      const weight = this.blinkRest + (1 - this.blinkRest) * blink * Math.min(1, this.blend);
      this.model.morph.setMorphWeightFromIndex(this.blink, weight);
    }
  }

  stop(): void {
    if (this.startedAt === null) return;
    this.startedAt = null;
    this.blend = this.naturalBlend = 0;
    if (this.root && this.rootPosition) this.root.position.copyFrom(this.rootPosition);
    for (const { bone, rest } of this.rotations) {
      bone.rotationQuaternion.copyFrom(rest);
    }
    if (this.blink !== undefined) {
      this.model.morph.setMorphWeightFromIndex(this.blink, this.blinkRest);
    }
  }
}
