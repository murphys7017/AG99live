import { ArcRotateCamera } from "@babylonjs/core/Cameras/arcRotateCamera";
import { Engine } from "@babylonjs/core/Engines/engine";
import { HemisphericLight } from "@babylonjs/core/Lights/hemisphericLight";
import { Color4 } from "@babylonjs/core/Maths/math.color";
import { Vector3 } from "@babylonjs/core/Maths/math.vector";
import { Mesh } from "@babylonjs/core/Meshes/mesh";
import type { AssetContainer } from "@babylonjs/core/assetContainer";
import { LoadAssetContainerAsync } from "@babylonjs/core/Loading/sceneLoader";
import { Scene } from "@babylonjs/core/scene";
import { MmdMesh } from "babylon-mmd/esm/Runtime/mmdMesh";
import { MmdStandardMaterialProxy } from "babylon-mmd/esm/Runtime/mmdStandardMaterialProxy";
import { RegisterMmdModelLoaderDefaultSharedMaterialBuilder } from "babylon-mmd/esm/Loader/mmdModelLoader";
import { GetMmdWasmInstance } from "babylon-mmd/esm/Runtime/Optimized/mmdWasmInstance";
import { MmdWasmInstanceTypeSPR } from "babylon-mmd/esm/Runtime/Optimized/InstanceType/singlePhysicsRelease";
import { MmdWasmPhysics } from "babylon-mmd/esm/Runtime/Optimized/Physics/mmdWasmPhysics";
import { MmdWasmRuntime } from "babylon-mmd/esm/Runtime/Optimized/mmdWasmRuntime";
import "babylon-mmd/esm/Loader/pmxLoader";
import {
  PmxActionRuntime,
  PMX_GESTURE_DURATION_MS,
  type PmxDragMotion,
  type PmxExpressionState,
  type PmxGazeTarget,
  type PmxGestureKind,
  type PmxMouthSignal,
} from "./pmxActionRuntime";
import {
  createPmxActionDirector,
  type PmxActionDirector,
  type PmxActionState,
} from "./pmxActionDirector";
import {
  normalizePmxIdlePreferences,
  type PmxIdlePreferences,
} from "./pmxIdlePreferences";
import { fetchPmxIdleProfile } from "./pmxIdleProfile";

RegisterMmdModelLoaderDefaultSharedMaterialBuilder();

export type PmxRuntimeStatus = "idle" | "loading" | "ready" | "failed" | "disposed";

export interface PmxAvatarRuntimeOptions {
  canvas: HTMLCanvasElement;
  clearColor?: Color4;
  cameraDistance?: number;
  cameraTarget?: Vector3;
}

export interface PmxPresentationSettings {
  scale: number;
  offsetX: number;
  offsetY: number;
}

const DEFAULT_PRESENTATION_SETTINGS: PmxPresentationSettings = {
  scale: 1,
  offsetX: 0,
  offsetY: 0,
};

/**
 * Isolated PMX renderer/runtime boundary.
 *
 * This class owns PMX model loading, MMD runtime creation, local idle pose
 * execution and resource lifecycle. It does not interpret Live2D plans or
 * touch the Live2D runtime. Formal 3D dialogue plans will be added later.
 */
export class PmxAvatarRuntime {
  readonly engine: Engine;
  readonly scene: Scene;

  private readonly _resizeHandler: () => void;
  private readonly _presentationUpdateHandler: () => void;
  private readonly _camera: ArcRotateCamera;
  private readonly _baseCameraDistance: number;
  private readonly _baseCameraTarget: Vector3;
  private _framedCameraDistance: number;
  private _framedCameraTarget: Vector3;
  private _presentationSettings: PmxPresentationSettings = DEFAULT_PRESENTATION_SETTINGS;
  private _assetContainer: AssetContainer | null = null;
  private _mmdModel: MmdWasmRuntime["models"][number] | null = null;
  private _mmdRuntime: MmdWasmRuntime | null = null;
  private _idleRuntime: PmxActionRuntime | null = null;
  private readonly _actionDirector: PmxActionDirector;
  private _idlePreferences: PmxIdlePreferences = normalizePmxIdlePreferences(null);
  private _idleEnabled = false;
  private _mouthSignalProvider: (() => PmxMouthSignal | null) | null = null;
  private _gazeTarget: PmxGazeTarget | null = null;
  private _mouthSignal: PmxMouthSignal | null = null;
  private _expression: PmxExpressionState | null = null;
  private _pendingLoad: AbortController | null = null;
  private _status: PmxRuntimeStatus = "idle";

  constructor(options: PmxAvatarRuntimeOptions) {
    this.engine = new Engine(options.canvas, true, {
      alpha: true,
      premultipliedAlpha: true,
      preserveDrawingBuffer: false,
      stencil: true,
    });
    this.scene = new Scene(this.engine);
    this.scene.clearColor = options.clearColor ?? new Color4(0, 0, 0, 0);
    this._actionDirector = createPmxActionDirector({
      onStateChanged: (state) => {
        this._idleRuntime?.setActionState(state);
      },
    });

    this._baseCameraDistance = options.cameraDistance ?? 18;
    this._baseCameraTarget = options.cameraTarget?.clone() ?? new Vector3(0, 10, 0);
    this._framedCameraDistance = this._baseCameraDistance;
    this._framedCameraTarget = this._baseCameraTarget.clone();
    this._camera = new ArcRotateCamera(
      "ag99-pmx-camera",
      Math.PI / 2,
      Math.PI / 2.2,
      this._baseCameraDistance,
      this._baseCameraTarget.clone(),
      this.scene,
    );
    new HemisphericLight(
      "ag99-pmx-key-light",
      new Vector3(0, 1, 0),
      this.scene,
    ).intensity = 1.0;

    this._resizeHandler = () => this.engine.resize();
    this._presentationUpdateHandler = () => {
      if (!this._idleRuntime) return;
      const mouthSignal = this._mouthSignalProvider
        ? this._mouthSignalProvider()
        : this._mouthSignal;
      this._idleRuntime.setMouthSignal(mouthSignal);
      this.setSpeaking(Boolean(mouthSignal && mouthSignal.intensity > 0.05));
      this._idleRuntime.update(
        performance.now(),
        this._idlePreferences,
        this._idleEnabled,
      );
    };
    window.addEventListener("resize", this._resizeHandler);
  }

  static async create(options: PmxAvatarRuntimeOptions): Promise<PmxAvatarRuntime> {
    const runtime = new PmxAvatarRuntime(options);
    try {
      const wasmInstance = await GetMmdWasmInstance(new MmdWasmInstanceTypeSPR());
      runtime._mmdRuntime = new MmdWasmRuntime(
        wasmInstance,
        runtime.scene,
        new MmdWasmPhysics(runtime.scene),
      );
      runtime._mmdRuntime.register(runtime.scene);
      // MMD registers its physics callback first. Register the presentation
      // callback afterwards so our single final pose writer runs after
      // physics and before the frame is rendered.
      runtime.scene.onBeforeRenderObservable.add(runtime._presentationUpdateHandler);
      runtime.engine.runRenderLoop(() => {
        runtime.scene.render();
      });
      return runtime;
    } catch (error) {
      runtime.dispose();
      throw error;
    }
  }

  private get mmdRuntime(): MmdWasmRuntime {
    if (!this._mmdRuntime) throw new Error("pmx_mmd_runtime_not_ready");
    return this._mmdRuntime;
  }

  private frameModel(
    rootMesh: Mesh,
    presentation: {
      facingYawDegrees: number;
      targetYBias: number;
      framingMargin: number;
    },
  ): void {
    rootMesh.computeWorldMatrix(true);
    const bounds = rootMesh.getHierarchyBoundingVectors(true);
    const height = Math.max(bounds.max.y - bounds.min.y, 1);
    const depth = Math.max(bounds.max.z - bounds.min.z, 1);
    const verticalDistance = height / (2 * Math.tan(this._camera.fov / 2));
    this._framedCameraDistance = Math.max(
      this._baseCameraDistance,
      verticalDistance,
      depth,
    ) * presentation.framingMargin;
    this._framedCameraTarget.copyFrom(bounds.min);
    this._framedCameraTarget.x = (bounds.min.x + bounds.max.x) / 2;
    this._framedCameraTarget.y = bounds.min.y + height * presentation.targetYBias;
    this._camera.alpha = Math.PI / 2
      + presentation.facingYawDegrees * Math.PI / 180;
  }

  get status(): PmxRuntimeStatus {
    return this._status;
  }

  setIdleEnabled(enabled: boolean): void {
    this._idleEnabled = enabled;
  }

  setIdlePreferences(preferences: Partial<PmxIdlePreferences>): void {
    this._idlePreferences = normalizePmxIdlePreferences({
      ...this._idlePreferences,
      ...preferences,
    });
  }

  get actionState(): PmxActionState {
    return this._actionDirector.state;
  }

  requestAction(state: PmxActionState): boolean {
    return this._actionDirector.request(state);
  }

  playGesture(gesture: PmxGestureKind): boolean {
    const actionRuntime = this._idleRuntime;
    if (!actionRuntime?.canPlayGesture(gesture)) return false;
    if (!this._actionDirector.request("explicit_gesture", PMX_GESTURE_DURATION_MS)) {
      return false;
    }
    return actionRuntime.playGesture(gesture);
  }

  releaseAction(reason?: string): void {
    this._actionDirector.release(reason);
  }

  resetActionState(reason?: string): void {
    this._actionDirector.reset(reason);
  }

  setDragMotion(motion: PmxDragMotion | null): void {
    this._idleRuntime?.setDragMotion(motion);
  }

  setSpeaking(enabled: boolean): void {
    if (enabled) {
      this._actionDirector.request("speaking");
    } else if (this._actionDirector.state === "speaking") {
      this._actionDirector.release("speaking_ended");
    }
  }

  setSleeping(enabled: boolean): void {
    if (enabled) {
      this._actionDirector.request("sleep");
    } else if (this._actionDirector.state === "sleep") {
      this._actionDirector.reset("wake");
    }
  }

  setGazeTarget(target: PmxGazeTarget | null): void {
    this._gazeTarget = target;
    this._idleRuntime?.setGazeTarget(target);
  }

  setMouthSignal(signal: PmxMouthSignal | null): void {
    this._mouthSignal = signal;
    this._idleRuntime?.setMouthSignal(signal);
  }

  setMouthSignalProvider(
    provider: (() => PmxMouthSignal | null) | null,
  ): void {
    this._mouthSignalProvider = provider;
  }

  setExpression(state: PmxExpressionState | null): void {
    this._expression = state;
    this._idleRuntime?.setExpression(state);
  }

  triggerTouchFeedback(): void {
    this._idleRuntime?.triggerTouchFeedback();
  }

  /**
   * Returns whether the PMX model occupies the local canvas point.
   *
   * The desktop window remains mouse-transparent while the cursor is outside
   * the model. Picking is deliberately kept inside the PMX runtime so the
   * Electron host only needs the resulting interaction state.
   */
  hitTest(canvasX: number, canvasY: number): boolean {
    if (
      this._status !== "ready"
      || !Number.isFinite(canvasX)
      || !Number.isFinite(canvasY)
    ) {
      return false;
    }

    const hit = this.scene.pick(
      canvasX,
      canvasY,
      (mesh) => mesh.isEnabled() && mesh.isVisible && mesh.isPickable,
      true,
      this._camera,
    );
    return Boolean(hit?.hit && hit.pickedMesh);
  }

  applyPresentationSettings(settings: Partial<PmxPresentationSettings>): void {
    this._presentationSettings = normalizePresentationSettings({
      ...this._presentationSettings,
      ...settings,
    });
    const normalized = this._presentationSettings;
    this._camera.radius = this._framedCameraDistance / normalized.scale;
    this._camera.target.x = this._framedCameraTarget.x - normalized.offsetX * 4;
    this._camera.target.y = this._framedCameraTarget.y + normalized.offsetY * 4;
  }

  async load(modelUrl: string): Promise<void> {
    if (this._status === "disposed") throw new Error("pmx_runtime_disposed");
    this._pendingLoad?.abort();
    const load = new AbortController();
    this._pendingLoad = load;
    this._status = "loading";
    this.releaseLoadedModel();

    try {
      if (!new URL(modelUrl).pathname.toLowerCase().endsWith(".pmx")) {
        throw new Error("pmx_model_url_extension_invalid");
      }
      const idleProfile = await fetchPmxIdleProfile(modelUrl, load.signal);
      const isCurrentLoad = (): boolean =>
        this._pendingLoad === load && !load.signal.aborted;
      if (!isCurrentLoad()) return;
      const assetContainer = await LoadAssetContainerAsync(
        modelUrl,
        this.scene,
        { pluginExtension: ".pmx" },
      );
      if (!isCurrentLoad()) {
        assetContainer.dispose();
        return;
      }
      const rootMesh = assetContainer.meshes.find(
        (mesh): mesh is Mesh =>
          mesh instanceof Mesh && MmdMesh.isMmdSkinnedMesh(mesh),
      );
      if (!rootMesh) {
        throw new Error("pmx_mmd_skinned_mesh_not_found");
      }

      assetContainer.addAllToScene();
      for (const mesh of assetContainer.meshes) {
        if (mesh.isEnabled() && mesh.isVisible) {
          mesh.isPickable = true;
        }
      }
      this.frameModel(rootMesh, idleProfile.presentation);
      this.applyPresentationSettings(this._presentationSettings);
      const mmdModel = this.mmdRuntime.createMmdModel(rootMesh, {
        materialProxyConstructor: MmdStandardMaterialProxy,
        buildPhysics: true,
      });
      if (!isCurrentLoad()) {
        this.mmdRuntime.destroyMmdModel(mmdModel);
        assetContainer.removeAllFromScene();
        assetContainer.dispose();
        return;
      }
      this._assetContainer = assetContainer;
      this._mmdModel = mmdModel;
      this._idleRuntime = new PmxActionRuntime(mmdModel, idleProfile);
      this._idleRuntime.setActionState(this._actionDirector.state);
      this._idleRuntime.setGazeTarget(this._gazeTarget);
      this._idleRuntime.setMouthSignal(this._mouthSignal);
      this._idleRuntime.setExpression(this._expression);
      this._status = "ready";
    } catch (error) {
      if (load.signal.aborted) return;
      this.releaseLoadedModel();
      this._status = "failed";
      throw error;
    } finally {
      if (this._pendingLoad === load) this._pendingLoad = null;
    }
  }

  dispose(): void {
    if (this._status === "disposed") return;
    this._pendingLoad?.abort();
    this._pendingLoad = null;
    window.removeEventListener("resize", this._resizeHandler);
    this.scene.onBeforeRenderObservable.removeCallback(this._presentationUpdateHandler);
    this.releaseLoadedModel();
    this._actionDirector.dispose();
    this._mmdRuntime?.dispose(this.scene);
    this._mmdRuntime = null;
    this.scene.dispose();
    this.engine.dispose();
    this._status = "disposed";
  }

  private releaseLoadedModel(): void {
    this._actionDirector.reset("model_released");
    this._idleRuntime?.stop();
    this._idleRuntime = null;
    if (this._mmdModel && this._mmdRuntime) {
      this._mmdRuntime.destroyMmdModel(this._mmdModel);
      this._mmdModel = null;
    }
    if (this._assetContainer) {
      this._assetContainer.removeAllFromScene();
      this._assetContainer.dispose();
      this._assetContainer = null;
    }
  }
}

function normalizePresentationSettings(
  settings: Partial<PmxPresentationSettings>,
): PmxPresentationSettings {
  const scale = Number(settings.scale);
  const offsetX = Number(settings.offsetX);
  const offsetY = Number(settings.offsetY);
  return {
    scale: Number.isFinite(scale) ? Math.max(0.8, Math.min(2, scale)) : DEFAULT_PRESENTATION_SETTINGS.scale,
    offsetX: Number.isFinite(offsetX) ? Math.max(-1.5, Math.min(1.5, offsetX)) : DEFAULT_PRESENTATION_SETTINGS.offsetX,
    offsetY: Number.isFinite(offsetY) ? Math.max(-1.5, Math.min(1.5, offsetY)) : DEFAULT_PRESENTATION_SETTINGS.offsetY,
  };
}
