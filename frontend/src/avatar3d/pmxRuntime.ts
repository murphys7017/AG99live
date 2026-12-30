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

RegisterMmdModelLoaderDefaultSharedMaterialBuilder();
await import("babylon-mmd/esm/Loader/pmxLoader");

export type PmxRuntimeStatus = "idle" | "loading" | "ready" | "failed" | "disposed";

export interface ResolvedPmxRuntimeModel {
  modelId: string;
  modelUrl: string;
  profileId: string;
  profileRevision: number;
  profileStatus: "resolved";
}

export interface PmxRuntimeLoadResult {
  modelId: string;
  profileId: string;
  profileRevision: number;
  meshCount: number;
  materialCount: number;
}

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
 * This class intentionally stops at model loading, MMD runtime creation and
 * resource lifecycle. It does not interpret motion plans or touch the Live2D
 * runtime. Motion plan execution will be added after the fixed-model loading
 * path has been visually verified.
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
  private _model: ResolvedPmxRuntimeModel | null = null;
  private _status: PmxRuntimeStatus = "idle";
  private _lastError = "";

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
    this._camera.attachControl(options.canvas, false);
    new HemisphericLight(
      "ag99-pmx-key-light",
      new Vector3(0, 1, 0),
      this.scene,
    ).intensity = 1.0;

    this.mmdRuntime = new MmdRuntime(this.scene);
    this.mmdRuntime.register(this.scene);
    this._resizeHandler = () => this.engine.resize();
    window.addEventListener("resize", this._resizeHandler);
    this.engine.runRenderLoop(() => this.scene.render());
  }

  get status(): PmxRuntimeStatus {
    return this._status;
  }

  get lastError(): string {
    return this._lastError;
  }

  get selectedModel(): ResolvedPmxRuntimeModel | null {
    return this._model;
  }

  applyPresentationSettings(settings: Partial<PmxPresentationSettings>): void {
    const normalized = normalizePresentationSettings(settings);
    this._camera.radius = this._baseCameraDistance / normalized.scale;
    this._camera.target.x = this._baseCameraTarget.x - normalized.offsetX * 4;
    this._camera.target.y = this._baseCameraTarget.y + normalized.offsetY * 4;
  }

  async load(model: ResolvedPmxRuntimeModel): Promise<PmxRuntimeLoadResult> {
    this.assertUsable();
    this._validateModelDescriptor(model);
    this._status = "loading";
    this._lastError = "";
    this.releaseLoadedModel();

    try {
      const assetContainer = await LoadAssetContainerAsync(
        model.modelUrl,
        this.scene,
        { pluginExtension: ".pmx" },
      );
      this._assetContainer = assetContainer;
      const rootMesh = assetContainer.meshes.find(
        (mesh): mesh is Mesh =>
          mesh instanceof Mesh && MmdMesh.isMmdSkinnedMesh(mesh),
      );
      if (!rootMesh) {
        this.releaseLoadedModel();
        throw new Error("pmx_mmd_skinned_mesh_not_found");
      }

      assetContainer.addAllToScene();
      const mmdModel = this.mmdRuntime.createMmdModel(rootMesh, {
        materialProxyConstructor: MmdStandardMaterialProxy,
        buildPhysics: false,
      });
      this._mmdModel = mmdModel;
      this._model = { ...model };
      this._status = "ready";
      return {
        modelId: model.modelId,
        profileId: model.profileId,
        profileRevision: model.profileRevision,
        meshCount: assetContainer.meshes.length,
        materialCount: assetContainer.materials.length,
      };
    } catch (error) {
      this.releaseLoadedModel();
      this._status = "failed";
      this._lastError = error instanceof Error ? error.message : String(error);
      throw error;
    }
  }

  dispose(): void {
    if (this._status === "disposed") return;
    window.removeEventListener("resize", this._resizeHandler);
    this.releaseLoadedModel();
    this.mmdRuntime.dispose(this.scene);
    this.scene.dispose();
    this.engine.dispose();
    this._model = null;
    this._status = "disposed";
  }

  private releaseLoadedModel(): void {
    if (this._mmdModel) {
      this.mmdRuntime.destroyMmdModel(this._mmdModel);
      this._mmdModel = null;
    }
    if (this._assetContainer) {
      this._assetContainer.removeAllFromScene();
      this._assetContainer.dispose();
      this._assetContainer = null;
    }
    this._model = null;
  }

  private assertUsable(): void {
    if (this._status === "disposed") {
      throw new Error("pmx_runtime_disposed");
    }
  }

  private _validateModelDescriptor(model: ResolvedPmxRuntimeModel): void {
    if (!model.modelId.trim()) throw new Error("pmx_model_id_required");
    if (!model.modelUrl.trim()) throw new Error("pmx_model_url_required");
    if (!model.profileId.trim()) throw new Error("pmx_profile_id_required");
    if (!Number.isInteger(model.profileRevision) || model.profileRevision < 1) {
      throw new Error("pmx_profile_revision_invalid");
    }
    if (model.profileStatus !== "resolved") {
      throw new Error("pmx_profile_must_be_resolved");
    }
    if (!model.modelUrl.toLowerCase().split("?")[0].endsWith(".pmx")) {
      throw new Error("pmx_model_url_extension_invalid");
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
