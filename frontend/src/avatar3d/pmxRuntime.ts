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
import type { MmdModel } from "babylon-mmd/esm/Runtime/mmdModel";
import { MmdRuntime } from "babylon-mmd/esm/Runtime/mmdRuntime";
import { MmdStandardMaterialProxy } from "babylon-mmd/esm/Runtime/mmdStandardMaterialProxy";
import { RegisterMmdModelLoaderDefaultSharedMaterialBuilder } from "babylon-mmd/esm/Loader/mmdModelLoader";
import { PmxActionRuntime } from "./pmxActionRuntime";
import {
  normalizePmxIdlePreferences,
  type PmxIdlePreferences,
} from "./pmxIdlePreferences";
import { fetchPmxIdleProfile } from "./pmxIdleProfile";

RegisterMmdModelLoaderDefaultSharedMaterialBuilder();
await import("babylon-mmd/esm/Loader/pmxLoader");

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
  readonly mmdRuntime: MmdRuntime;

  private readonly _resizeHandler: () => void;
  private readonly _camera: ArcRotateCamera;
  private readonly _baseCameraDistance: number;
  private readonly _baseCameraTarget: Vector3;
  private _assetContainer: AssetContainer | null = null;
  private _mmdModel: MmdModel | null = null;
  private _idleRuntime: PmxActionRuntime | null = null;
  private _idlePreferences: PmxIdlePreferences = normalizePmxIdlePreferences(null);
  private _idleEnabled = false;
  private _pendingLoad: AbortController | null = null;
  private _status: PmxRuntimeStatus = "idle";

  constructor(options: PmxAvatarRuntimeOptions) {
    this.engine = new Engine(options.canvas, true);
    this.scene = new Scene(this.engine);
    this.scene.clearColor = options.clearColor ?? new Color4(0, 0, 0, 0);

    this._baseCameraDistance = options.cameraDistance ?? 18;
    this._baseCameraTarget = options.cameraTarget?.clone() ?? new Vector3(0, 10, 0);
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

    this.mmdRuntime = new MmdRuntime(this.scene);
    this.mmdRuntime.register(this.scene);
    this._resizeHandler = () => this.engine.resize();
    window.addEventListener("resize", this._resizeHandler);
    this.engine.runRenderLoop(() => {
      if (this._idleRuntime && this._idleEnabled) {
        this._idleRuntime.update(performance.now(), this._idlePreferences);
      }
      this.scene.render();
    });
  }

  get status(): PmxRuntimeStatus {
    return this._status;
  }

  setIdleEnabled(enabled: boolean): void {
    this._idleEnabled = enabled;
    if (!enabled) this._idleRuntime?.stop();
  }

  setIdlePreferences(preferences: Partial<PmxIdlePreferences>): void {
    this._idlePreferences = normalizePmxIdlePreferences({
      ...this._idlePreferences,
      ...preferences,
    });
  }

  applyPresentationSettings(settings: Partial<PmxPresentationSettings>): void {
    const normalized = normalizePresentationSettings(settings);
    this._camera.radius = this._baseCameraDistance / normalized.scale;
    this._camera.target.x = this._baseCameraTarget.x - normalized.offsetX * 4;
    this._camera.target.y = this._baseCameraTarget.y + normalized.offsetY * 4;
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
      const mmdModel = this.mmdRuntime.createMmdModel(rootMesh, {
        materialProxyConstructor: MmdStandardMaterialProxy,
        buildPhysics: false,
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
    this.releaseLoadedModel();
    this.mmdRuntime.dispose(this.scene);
    this.scene.dispose();
    this.engine.dispose();
    this._status = "disposed";
  }

  private releaseLoadedModel(): void {
    this._idleRuntime?.stop();
    this._idleRuntime = null;
    if (this._mmdModel) {
      this.mmdRuntime.destroyMmdModel(this._mmdModel);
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
