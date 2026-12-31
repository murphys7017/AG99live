/**
 * Copyright(c) Live2D Inc. All rights reserved.
 *
 * Use of this source code is governed by the Live2D Open Software license
 * that can be found at https://www.live2d.com/eula/live2d-open-software-license-agreement_en.html.
 */

import { CubismDefaultParameterId } from "@framework/cubismdefaultparameterid";
import { CubismModelSettingJson } from "@framework/cubismmodelsettingjson";
import {
  BreathParameterData,
  CubismBreath,
} from "@framework/effect/cubismbreath";
import { CubismEyeBlink } from "@framework/effect/cubismeyeblink";
import { ICubismModelSetting } from "@framework/icubismmodelsetting";
import { CubismIdHandle } from "@framework/id/cubismid";
import { CubismFramework } from "@framework/live2dcubismframework";
import { CubismMatrix44 } from "@framework/math/cubismmatrix44";
import { CubismUserModel } from "@framework/model/cubismusermodel";
import type { CubismModel } from "@framework/model/cubismmodel";
import {
  ACubismMotion,
  FinishedMotionCallback,
} from "@framework/motion/acubismmotion";
import { CubismExpressionMotion } from "@framework/motion/cubismexpressionmotion";
import { CubismMotionCurveTarget } from "@framework/motion/cubismmotioninternal";
import { SpeechGaze } from "./speechgaze";
import { CubismMotion } from "@framework/motion/cubismmotion";
import { CubismPhysicsJson } from "@framework/physics/cubismphysicsjson";
import {
  CubismMotionQueueEntryHandle,
  InvalidMotionQueueEntryHandleValue,
} from "@framework/motion/cubismmotionqueuemanager";
import { csmMap } from "@framework/type/csmmap";
import { csmRect } from "@framework/type/csmrectf";
import { csmString } from "@framework/type/csmstring";
import { csmVector } from "@framework/type/csmvector";
import {
  CSM_ASSERT,
  CubismLogError,
  CubismLogInfo,
} from "@framework/utils/cubismdebug";

import * as LAppDefine from "./lappdefine";
import { frameBuffer, LAppDelegate } from "./lappdelegate";
import { canvas, gl } from "./lappglmanager";
import { LAppPal } from "./lapppal";
import { live2dFrameMetrics } from "./framemetrics";
import {
  prepareDirectParameterExecution,
  type DirectParameterExecutionPlan,
  type DirectParameterPlanInput,
  type DirectParameterPlanStartOptions,
  type DirectParameterPlanTerminalEvent,
  type DirectParameterPlanTerminalStatus,
} from "./directparameterplan";
import {
  PARAMETER_MIX_PRIORITY,
  type ActiveDirectParameterFrameState,
  type ActiveInteractionGazeState,
  type ActiveInteractionSwayState,
  type DirectSemanticParameterBinding,
  type MotionResourceParameterFrame,
  type ParameterContribution,
} from "./parametermixer";
import type {
  GazeTarget, InteractionGazeInput, InteractionSwayInput, MotionResourceLifecycleCallbacks,
  IdleParameterPlanTerminalCallback,
} from "../../../types/live2d-runtime";
import {
  ActiveParameterRuntime,
  type ActiveBodyMotionTrack,
  type ActiveParameterFrameFailure,
  type ExternalAudioSignalSourceOptions,
} from "./activeparameterruntime";
import type { BodyMotionPlaybackTrack } from "../../../types/bodyMotionTrack.js";
import { TextureInfo } from "./lapptexturemanager";
import { CubismMoc } from "@framework/model/cubismmoc";
import {
  cancelLive2DModelLoad,
  getLive2DModelLoadState,
  isLive2DModelLoadActive,
  markLive2DModelFailed,
  markLive2DModelReady,
} from "./modelreadiness";

enum LoadStep {
  LoadAssets,
  LoadModel,
  WaitLoadModel,
  LoadExpression,
  WaitLoadExpression,
  LoadPhysics,
  WaitLoadPhysics,
  LoadPose,
  WaitLoadPose,
  SetupBreath,
  LoadUserData,
  WaitLoadUserData,
  SetupEyeBlinkIds,
  SetupLipSyncIds,
  SetupLayout,
  LoadMotion,
  WaitLoadMotion,
  CompleteInitialize,
  CompleteSetupModel,
  LoadTexture,
  WaitLoadTexture,
  CompleteSetup,
}

const DIRECT_MAX_MISSING_AXIS_BINDINGS = 3;
const DIRECT_MAX_SUPPLEMENTARY_BINDING_FAILURES = 3;

interface DirectParameterPlanState extends ActiveDirectParameterFrameState {
  observedValues: Map<number, number>;
  presentation: NonNullable<DirectParameterPlanTerminalEvent["presentation"]>;
  /** 本次参数计划的唯一标识符。由 startDirectParameterPlan 生成并回传。 */
  runId: string;
  /** 参数计划完成时的回调。 */
  onTerminal?: (event: DirectParameterPlanTerminalEvent) => void;
  /** Expression resources are owned by the direct plan that started them. */
  expressionId: string | null;
  /** 防止重复发射完成事件 */
  terminalEmitted: boolean;
}

type DirectParameterPlanCandidate =
  | { ok: true; state: DirectParameterPlanState }
  | { ok: false; reason: string };

/**
 * ユーザーが実際に使用するモデルの実装クラス<br>
 * モデル生成、機能コンポーネント生成、更新処理とレンダリングの呼び出しを行う。
 */
export class LAppModel extends CubismUserModel {
  private readonly _loadGeneration = getLive2DModelLoadState().generation;
  private _released = false;
  private readonly blinkParameters = new Set<string>();
  private readonly blinkParametersByIndex = new Map<number, string>();
  private readonly gazeParameters = new Set(["ParamEyeBallX", "ParamEyeBallY"]);
  private readonly resourceParameters = new WeakMap<ACubismMotion, Set<string>>();
  private readonly frameParameterContributions: ParameterContribution[] = [];
  private _motionResourceBaseValues: Float32Array<ArrayBufferLike> = new Float32Array(0);
  private _motionResourceTargetValues: Float32Array<ArrayBufferLike> = new Float32Array(0);
  private readonly speechGaze = new SpeechGaze();
  private _activeMotionResourceStop: ((reason: string) => void) | null = null;
  private _activeMotionResourceHandle = InvalidMotionQueueEntryHandleValue;
  private _activeMotionResourceFinish: (() => void) | null = null;
  private _activeMotionResourceClockReader: { getElapsedMs: () => number | null } | null = null;
  private _activeMotionResourceClockElapsedMs: number | null = null;
  private _activeMotionResourceFirstFrameLogged = false;
  private _lastLoggedDirectPlanNotReadyState: LoadStep | null = null;

  private failModelLoad(reason: string, error?: unknown): void {
    if (!this.isLoadActive()) {
      return;
    }
    const details = error instanceof Error ? error.message : String(error ?? "");
    const message = details ? `${reason}:${details}` : reason;
    CubismLogError(message);
    markLive2DModelFailed(this._loadGeneration, message);
  }

  private isLoadActive(): boolean {
    return !this._released && isLive2DModelLoadActive(this._loadGeneration);
  }

  private requireActiveLoad(): void {
    if (!this.isLoadActive()) {
      throw new Error("live2d_model_load_cancelled");
    }
  }

  private async fetchRequiredArrayBuffer(path: string): Promise<ArrayBuffer> {
    this.requireActiveLoad();
    const response = await fetch(path);
    if (!response.ok) {
      throw new Error(`http_${response.status}:${path}`);
    }
    const arrayBuffer = await response.arrayBuffer();
    this.requireActiveLoad();
    return arrayBuffer;
  }

  private async fetchRuntimeArrayBuffer(path: string): Promise<ArrayBuffer> {
    if (this._released) {
      throw new Error("live2d_model_released");
    }
    const response = await fetch(path);
    if (!response.ok) {
      throw new Error(`http_${response.status}:${path}`);
    }
    const arrayBuffer = await response.arrayBuffer();
    if (this._released) {
      throw new Error("live2d_model_released");
    }
    return arrayBuffer;
  }

  public override release(): void {
    if (this._released) {
      return;
    }
    this._released = true;
    cancelLive2DModelLoad(this._loadGeneration, "live2d_model_load_released");
    const releaseErrors: unknown[] = [];
    const releaseStep = (step: string, action: () => void): void => {
      try {
        action();
      } catch (error) {
        console.error(`[LAppModel] ${step} failed during release.`, error);
        releaseErrors.push(error);
      }
    };
    releaseStep("direct parameter plan stop", () =>
      this.stopDirectParameterPlan("direct_parameter_plan_model_released", "stopped"));
    releaseStep("motion resource stop", () => this.stopMotion("motion_model_released"));
    releaseStep("active parameter runtime reset", () => this._activeParameterRuntime.reset());
    releaseStep("Cubism model release", () => super.release());
    if (releaseErrors.length > 0) {
      throw releaseErrors[0];
    }
  }

  /**
   * model3.jsonが置かれたディレクトリとファイルパスからモデルを生成する
   * @param dir
   * @param fileName
   */
  public loadAssets(dir: string, fileName: string): void {
    this._modelHomeDir = dir;

    this.fetchRequiredArrayBuffer(`${this._modelHomeDir}${fileName}`)
      .then((arrayBuffer) => {
        const setting: ICubismModelSetting = new CubismModelSettingJson(
          arrayBuffer,
          arrayBuffer.byteLength
        );

        // ステートを更新
        this._state = LoadStep.LoadModel;

        // 結果を保存
        this.setupModel(setting);
      })
      .catch((error) => {
        this.failModelLoad(`live2d_model_setting_load_failed:${this._modelHomeDir}${fileName}`, error);
      });
  }

  /**
   * model3.jsonからモデルを生成する。
   * model3.jsonの記述に従ってモデル生成、モーション、物理演算などのコンポーネント生成を行う。
   *
   * @param setting ICubismModelSettingのインスタンス
   */
  private setupModel(setting: ICubismModelSetting): void {
    this._updating = true;
    this._initialized = false;

    this._modelSetting = setting;

    // Log hit areas information
    const hitAreasCount = this._modelSetting.getHitAreasCount();
    console.log(`Model has ${hitAreasCount} hit areas`);

    // CubismModel
    if (this._modelSetting.getModelFileName() != "") {
      const modelFileName = this._modelSetting.getModelFileName();

      this.fetchRequiredArrayBuffer(`${this._modelHomeDir}${modelFileName}`)
        .then((arrayBuffer) => {
          this.loadModel(arrayBuffer, this._mocConsistency, LAppDefine.CurrentKScale);
          this._state = LoadStep.LoadExpression;

          // callback
          loadCubismExpression();
        })
        .catch((error) => this.failModelLoad("live2d_moc_load_failed", error));

      this._state = LoadStep.WaitLoadModel;
    } else {
      LAppPal.printMessage("Model data does not exist.");
    }

    // Expression
    const loadCubismExpression = (): void => {
      if (this._modelSetting.getExpressionCount() > 0) {
        const count: number = this._modelSetting.getExpressionCount();

        for (let i = 0; i < count; i++) {
          const expressionName = this._modelSetting.getExpressionName(i);
          const expressionFileName =
            this._modelSetting.getExpressionFileName(i);

          this.fetchRequiredArrayBuffer(`${this._modelHomeDir}${expressionFileName}`)
            .then((arrayBuffer) => {
              const motion: ACubismMotion = this.loadExpression(
                arrayBuffer,
                arrayBuffer.byteLength,
                expressionName
              );

              if (this._expressions.getValue(expressionName) != null) {
                ACubismMotion.delete(
                  this._expressions.getValue(expressionName)
                );
                this._expressions.setValue(expressionName, null);
              }

              this._expressions.setValue(expressionName, motion);

              this._expressionCount++;

              if (this._expressionCount >= count) {
                this._state = LoadStep.LoadPhysics;

                // callback
                loadCubismPhysics();
              }
            })
            .catch((error) => this.failModelLoad("live2d_expression_load_failed", error));
        }
        this._state = LoadStep.WaitLoadExpression;
      } else {
        this._state = LoadStep.LoadPhysics;

        // callback
        loadCubismPhysics();
      }
    };

    // Physics
    const loadCubismPhysics = (): void => {
      if (this._modelSetting.getPhysicsFileName() != "") {
        const physicsFileName = this._modelSetting.getPhysicsFileName();

        this.fetchRequiredArrayBuffer(`${this._modelHomeDir}${physicsFileName}`)
          .then((arrayBuffer) => {
            this.loadPhysics(arrayBuffer, arrayBuffer.byteLength);
            this.configurePhysicsResponseParameterIds(
              arrayBuffer,
              arrayBuffer.byteLength,
            );
            this.setPhysicsResponseScale(LAppDefine.PHYSICS_RESPONSE_SCALE);
            this.setPhysicsResponseProtectedParameterIds(
              LAppDefine.PHYSICS_RESPONSE_PROTECTED_PARAMETER_IDS,
            );

            this._state = LoadStep.LoadPose;

            // callback
            loadCubismPose();
          })
          .catch((error) => this.failModelLoad("live2d_physics_load_failed", error));
        this._state = LoadStep.WaitLoadPhysics;
      } else {
        this._state = LoadStep.LoadPose;

        // callback
        loadCubismPose();
      }
    };

    // Pose
    const loadCubismPose = (): void => {
      if (this._modelSetting.getPoseFileName() != "") {
        const poseFileName = this._modelSetting.getPoseFileName();

        this.fetchRequiredArrayBuffer(`${this._modelHomeDir}${poseFileName}`)
          .then((arrayBuffer) => {
            this.loadPose(arrayBuffer, arrayBuffer.byteLength);

            this._state = LoadStep.SetupBreath;

            // callback
            setupBreath();
          })
          .catch((error) => this.failModelLoad("live2d_pose_load_failed", error));
        this._state = LoadStep.WaitLoadPose;
      } else {
        this._state = LoadStep.SetupBreath;

        // callback
        setupBreath();
      }
    };

    // Breath
    const setupBreath = (): void => {
      this._breath = CubismBreath.create();

      const breathParameters: csmVector<BreathParameterData> = new csmVector();
      breathParameters.pushBack(
        new BreathParameterData(this._idParamAngleX, 0.0, 15.0, 6.5345, 0.5)
      );
      breathParameters.pushBack(
        new BreathParameterData(this._idParamAngleY, 0.0, 8.0, 3.5345, 0.5)
      );
      breathParameters.pushBack(
        new BreathParameterData(this._idParamAngleZ, 0.0, 10.0, 5.5345, 0.5)
      );
      breathParameters.pushBack(
        new BreathParameterData(this._idParamBodyAngleX, 0.0, 4.0, 15.5345, 0.5)
      );

      // Add null check for CubismFramework.getIdManager()
      const idManager = CubismFramework.getIdManager();
      if (idManager) {
        const breathParameterId = idManager.getId(CubismDefaultParameterId.ParamBreath);
        if (breathParameterId) {
          breathParameters.pushBack(
            new BreathParameterData(breathParameterId, 0.5, 0.5, 3.2345, 1)
          );
        }
      }

      this._breath.setParameters(breathParameters);
      this._state = LoadStep.LoadUserData;

      // callback
      loadUserData();
    };

    // UserData
    const loadUserData = (): void => {
      if (this._modelSetting.getUserDataFile() != "") {
        const userDataFile = this._modelSetting.getUserDataFile();

        this.fetchRequiredArrayBuffer(`${this._modelHomeDir}${userDataFile}`)
          .then((arrayBuffer) => {
            this.loadUserData(arrayBuffer, arrayBuffer.byteLength);

            this._state = LoadStep.SetupEyeBlinkIds;

            // callback
            setupEyeBlinkIds();
          })
          .catch((error) => this.failModelLoad("live2d_user_data_load_failed", error));

        this._state = LoadStep.WaitLoadUserData;
      } else {
        this._state = LoadStep.SetupEyeBlinkIds;

        // callback
        setupEyeBlinkIds();
      }
    };

    // EyeBlinkIds
    const setupEyeBlinkIds = (): void => {

      const eyeBlinkIdCount: number =
        this._modelSetting.getEyeBlinkParameterCount();

      for (let i = 0; i < eyeBlinkIdCount; ++i) {
        this._eyeBlinkIds.pushBack(
          this._modelSetting.getEyeBlinkParameterId(i)
        );
      }

      if (eyeBlinkIdCount === 0) {
        const lids = ["ParamEyeLOpen", "ParamEyeROpen"].map(
          id => CubismFramework.getIdManager().getId(id),
        );
        if (lids.every(id => this.isParameterIndexWritable(this._model.getParameterIndex(id)))) {
          for (const id of lids) this._eyeBlinkIds.pushBack(id);
        }
      }
      if (this._eyeBlinkIds.getSize() > 0) {
        this._eyeBlink = CubismEyeBlink.create();
        this._eyeBlink.setParameterIds(this._eyeBlinkIds);
        for (let i = 0; i < this._eyeBlinkIds.getSize(); i++) {
          const id = this._eyeBlinkIds.at(i);
          const parameterIdRaw = id.getString().s;
          const parameterIndex = this._model.getParameterIndex(id);
          this.blinkParameters.add(parameterIdRaw);
          if (this.isParameterIndexWritable(parameterIndex)) {
            this.blinkParametersByIndex.set(parameterIndex, parameterIdRaw);
          }
        }
      }
      this._state = LoadStep.SetupLipSyncIds;

      // callback
      setupLipSyncIds();
    };

    // LipSyncIds
    const setupLipSyncIds = (): void => {

      const lipSyncIdCount = this._modelSetting.getLipSyncParameterCount();

      for (let i = 0; i < lipSyncIdCount; ++i) {
        this._lipSyncIds.pushBack(this._modelSetting.getLipSyncParameterId(i));
      }

      if (this._lipSyncIds.getSize() === 0) {
        console.error(
          "[LAppModel] model3.json does not declare a LipSync parameter group.",
        );
      }

      this._state = LoadStep.SetupLayout;

      // callback
      setupLayout();
    };

    // Layout
    const setupLayout = (): void => {
      const layout: csmMap<string, number> = new csmMap<string, number>();

      if (this._modelSetting == null || this._modelMatrix == null) {
        CubismLogError("Failed to setupLayout().");
        return;
      }

      this._modelSetting.getLayoutMap(layout);
      this._modelMatrix.setupFromLayout(layout);
      this._state = LoadStep.LoadMotion;

      // callback
      loadCubismMotion();
    };

    // Motion
    const loadCubismMotion = (): void => {
      this._state = LoadStep.WaitLoadMotion;
      this._model.saveParameters();
      this._allMotionCount = 0;
      this._motionCount = 0;
      const group: string[] = [];

      const motionGroupCount: number = this._modelSetting.getMotionGroupCount();

      // モーションの総数を求める
      for (let i = 0; i < motionGroupCount; i++) {
        group[i] = this._modelSetting.getMotionGroupName(i);
        this._allMotionCount += this._modelSetting.getMotionCount(group[i]);
      }

      // Check if there are no actual motions to load, even if groups exist
      if (this._allMotionCount == 0) {
        this._state = LoadStep.LoadTexture;

        // 全てのモーションを停止する
        this._motionManager.stopAllMotions();

        this._updating = false;
        this._initialized = true;

        this.createRenderer();
        this.configureModelMasking();
        this.setupTextures();
        this.getRenderer().startUp(gl);
        return;
      }

      // モーションの読み込み
      for (let i = 0; i < motionGroupCount; i++) {
        this.preLoadMotionGroup(group[i]);
      }

    };
  }

  /**
   * テクスチャのセットアップ
   */
  private setupTextures(): void {
    console.log('Setting up textures for model:', this._modelHomeDir);

    // iPhoneでのアルファ品質向上のためTypescriptではpremultipliedAlphaを採用 (Reverted to likely original)
    const usePremultiply = true;

    if (this._state == LoadStep.LoadTexture) {
      // テクスチャ読み込み用
      const textureCount: number = this._modelSetting.getTextureCount();

      for (
        let modelTextureNumber = 0;
        modelTextureNumber < textureCount;
        modelTextureNumber++
      ) {
        // テクスチャ名が空文字だった場合はロード・バインド処理をスキップ
        if (this._modelSetting.getTextureFileName(modelTextureNumber) == "") {
          this.failModelLoad(`live2d_texture_name_empty:${modelTextureNumber}`);
          return;
        }

        // WebGLのテクスチャユニットにテクスチャをロードする
        let texturePath =
          this._modelSetting.getTextureFileName(modelTextureNumber);
        texturePath = this._modelHomeDir + texturePath;

        // ロード完了時に呼び出すコールバック関数
        const onLoad = (textureInfo: TextureInfo): void => {
          if (!this.isLoadActive()) {
            return;
          }
          this.getRenderer().bindTexture(modelTextureNumber, textureInfo.id);

          this._textureCount++;

          if (this._textureCount >= textureCount) {
            // ロード完了
            this._state = LoadStep.CompleteSetup;
            markLive2DModelReady(this._loadGeneration);
          }
        };

        // 読み込み
        LAppDelegate.getInstance()
          .getTextureManager()
          .createTextureFromPngFile(
            texturePath,
            usePremultiply,
            onLoad,
            (error) => this.failModelLoad(`live2d_texture_load_failed:${texturePath}`, error),
          );
        this.getRenderer().setIsPremultipliedAlpha(usePremultiply);
      }

      this._state = LoadStep.WaitLoadTexture;

      if (textureCount === 0) {
        this._state = LoadStep.CompleteSetup;
        markLive2DModelReady(this._loadGeneration);
      }
    }
  }

  /**
   * レンダラを再構築する
   */
  public reloadRenderer(): void {
    this.deleteRenderer();
    this.createRenderer();
    this.configureModelMasking();
    this.setupTextures();
  }

  /**
   * Apply renderer settings required by models with dense facial clipping.
   * The model asset owns this compatibility hint; the wire and motion layers
   * remain unchanged.
   */
  private configureModelMasking(): void {
    const modelHomeDir = String(this._modelHomeDir || "")
      .replace(/\\/g, "/")
      .toLowerCase();
    if (!modelHomeDir.includes("/deepseek/")) {
      return;
    }
    const renderer = this.getRenderer();
    renderer.useHighPrecisionMask(true);
    renderer.setClippingMaskBufferSize(1024);
  }

  /**
   * 更新
   */
  public update(): void {
    const updateStartedAt = performance.now();
    if (this._state != LoadStep.CompleteSetup) {
      if (
        this._directParameterPlanState
        && this._lastLoggedDirectPlanNotReadyState !== this._state
      ) {
        this._lastLoggedDirectPlanNotReadyState = this._state;
        console.warn("[LAppModel] active direct parameter plan cannot render: model not ready.", {
          state: this._state,
          runId: this._directParameterPlanState.runId,
        });
      }
      return;
    }
    this._lastLoggedDirectPlanNotReadyState = null;

    const deltaTimeSeconds: number = LAppPal.getDeltaTime();
    this._userTimeSeconds += deltaTimeSeconds;
    if (this._tapExpressionExpiresAtSeconds !== null
      && this._userTimeSeconds >= this._tapExpressionExpiresAtSeconds) {
      this._tapExpressionExpiresAtSeconds = null;
      this.stopExpression();
    }
    const ambientMotionEnabled = LAppDefine.AMBIENT_MOTION_ENABLED;

    this._dragManager.update(deltaTimeSeconds);
    this._dragX = this._dragManager.getX();
    this._dragY = this._dragManager.getY();
    const audioSignals = this._activeParameterRuntime.advanceSpeechFrame(
      deltaTimeSeconds,
      this._lipsync === true,
    );

    this.updateParameterFrame(
      updateStartedAt,
      deltaTimeSeconds,
      ambientMotionEnabled,
      audioSignals,
    );
  }

  private updateParameterFrame(
    updateStartedAt: number,
    deltaTimeSeconds: number,
    ambientMotionEnabled: boolean,
    audioSignals: ReturnType<ActiveParameterRuntime["advanceSpeechFrame"]>,
  ): void {
    const motionResourceSource = this.resolveMotionResourceSource();
    const frameStartFailure = this._activeParameterRuntime.beginFrame(
      this._model,
      motionResourceSource,
      deltaTimeSeconds,
    );
    if (frameStartFailure) {
      this.handleParameterMixerFailure(frameStartFailure);
      return;
    }
    try {
      // モーションによるパラメータ更新の有無
      let motionUpdated = false;
      let motionResourceBaseValues: Float32Array | null = null;
      let motionResourceFrame: MotionResourceParameterFrame | undefined;

      //--------------------------------------------------------------------------
      // Read the preceding rendered pose before motion restores its base values.
      this._activeParameterRuntime.observePresentedGaze(this._model);
      this._model.loadParameters(); // 前回セーブされた状態をロード
      if (motionResourceSource !== "model_base") {
        this._motionResourceBaseValues = this.captureParameterValues(
          this._model,
          this._motionResourceBaseValues,
        );
        motionResourceBaseValues = this._motionResourceBaseValues;
      }
      if (!this._motionManager.isFinished()) {
        const motionDeltaTimeSeconds = this.resolveMotionResourceDeltaTime(
          deltaTimeSeconds,
        );
        motionUpdated = this._motionManager.updateMotion(
          this._model,
          motionDeltaTimeSeconds
        ); // モーションを更新
        if (
          this._activeMotionResourceHandle !== InvalidMotionQueueEntryHandleValue
          && !this._activeMotionResourceFirstFrameLogged
        ) {
          this._activeMotionResourceFirstFrameLogged = true;
          console.info("[LAppModel] motion resource first frame applied.", {
            handle: this._activeMotionResourceHandle,
            renderDeltaMs: Math.round(deltaTimeSeconds * 1000),
            motionDeltaMs: Math.round(motionDeltaTimeSeconds * 1000),
            motionUpdated,
            currentPriority: this._motionManager.getCurrentPriority(),
            reservePriority: this._motionManager.getReservePriority(),
          });
        }
        this.completeActiveMotionResourceIfFinished();
      }
      if (motionUpdated && motionResourceBaseValues) {
        this._motionResourceTargetValues = this.captureParameterValues(
          this._model,
          this._motionResourceTargetValues,
        );
        motionResourceFrame = {
          source: motionResourceSource,
          baseValues: motionResourceBaseValues,
          targetValues: this._motionResourceTargetValues,
        };
      }
      this._model.saveParameters(); // 状態を保存
      //--------------------------------------------------------------------------

      const frameContributions = this.frameParameterContributions;
      frameContributions.length = 0;
      if (this._expressionManager != null) {
        const expressionFrame = this._expressionManager.updateMotionParameters(
          this._model,
          deltaTimeSeconds,
        );
        for (const expression of expressionFrame.parameters) {
          if (expression.weight <= 0) continue;
          const parameterIdRaw = expression.parameterId.getString().s;
          const parameterIndex = this._model.getParameterIndex(expression.parameterId);
          if (!this.isParameterIndexWritable(parameterIndex)) continue;
          frameContributions.push({
            parameterIdRaw,
            parameterIndex,
            owner: "expression",
            source: "cubism_expression",
            value: expression.value,
            weight: expression.weight,
            priority: PARAMETER_MIX_PRIORITY.expression,
          });
        }
      }

      // ドラッグによる変化
      // ドラッグによる顔の向きの調整
      this.appendNormalizedParameterContribution(
        frameContributions,
        this._idParamAngleX,
        this._dragX,
        "drag",
        "drag:angle_x",
        PARAMETER_MIX_PRIORITY.drag,
      );
      this.appendNormalizedParameterContribution(
        frameContributions,
        this._idParamAngleY,
        this._dragY,
        "drag",
        "drag:angle_y",
        PARAMETER_MIX_PRIORITY.drag,
      );
      this.appendNormalizedParameterContribution(
        frameContributions,
        this._idParamAngleZ,
        this._dragX * this._dragY * -1,
        "drag",
        "drag:angle_z",
        PARAMETER_MIX_PRIORITY.drag,
      );

      // ドラッグによる体の向きの調整
      this.appendNormalizedParameterContribution(
        frameContributions,
        this._idParamBodyAngleX,
        this._dragX,
        "drag",
        "drag:body_angle_x",
        PARAMETER_MIX_PRIORITY.drag,
      );

      // ドラッグによる目の向きの調整
      this.appendNormalizedParameterContribution(
        frameContributions,
        this._idParamEyeBallX,
        this._dragX,
        "drag",
        "drag:eye_ball_x",
        PARAMETER_MIX_PRIORITY.drag,
      );
      this.appendNormalizedParameterContribution(
        frameContributions,
        this._idParamEyeBallY,
        this._dragY,
        "drag",
        "drag:eye_ball_y",
        PARAMETER_MIX_PRIORITY.drag,
      );

      const allowGlance = ambientMotionEnabled
        && Math.abs(this._dragX) + Math.abs(this._dragY) < 0.001
        && !this._activeParameterRuntime.hasInteractionGaze
        && !this.eyesOwned(this.gazeParameters);
      this.speechGaze.advance(deltaTimeSeconds, allowGlance, audioSignals.sourceActive, audioSignals.voiced);
      if (this.speechGaze.x || this.speechGaze.y) {
        this.appendNormalizedParameterContribution(
          frameContributions,
          this._idParamEyeBallX,
          this.speechGaze.x,
          "speech_gaze",
          "speech_gaze:eye_ball_x",
          PARAMETER_MIX_PRIORITY.speechGaze,
        );
        this.appendNormalizedParameterContribution(
          frameContributions,
          this._idParamEyeBallY,
          this.speechGaze.y,
          "speech_gaze",
          "speech_gaze:eye_ball_y",
          PARAMETER_MIX_PRIORITY.speechGaze,
        );
      }

      // 呼吸など
      if (ambientMotionEnabled && this._breath != null) {
        for (const breath of this._breath.updateParameterValues(deltaTimeSeconds)) {
          if (breath.weight <= 0) continue;
          const parameterIdRaw = breath.parameterId.getString().s;
          const parameterIndex = this._model.getParameterIndex(breath.parameterId);
          if (!this.isParameterIndexWritable(parameterIndex)) continue;
          frameContributions.push({
            parameterIdRaw,
            parameterIndex,
            owner: "breath",
            source: "cubism_breath",
            value: breath.value,
            weight: breath.weight,
            priority: PARAMETER_MIX_PRIORITY.breath,
            operation: "offset",
          });
        }
      }
      // The mixer layers this multiplicative blink over explicit eye poses.
      const eyeOpenness = this._eyeBlink?.advanceOpenness(
        deltaTimeSeconds,
        ambientMotionEnabled,
      ) ?? 1;
      if (eyeOpenness < 1) {
        for (const [parameterIndex, parameterIdRaw] of this.blinkParametersByIndex) {
          frameContributions.push({
            parameterIdRaw,
            parameterIndex,
            owner: "automatic_blink",
            source: "automatic_blink",
            value: eyeOpenness,
            weight: 1,
            priority: PARAMETER_MIX_PRIORITY.automaticBlink,
            operation: "multiply",
          });
        }
      }

      // All AG99 active parameters are resolved once before Physics consumes them.
      const parameterMixStartedAt = performance.now();
      let parameterMixerFailure: ActiveParameterFrameFailure | null = null;
      try {
        const frameResult = this._activeParameterRuntime.applyFrame({
          model: this._model,
          directPlan: this._directParameterPlanState,
          motionResourceFrame,
          deltaTimeSeconds,
          externalContributions: frameContributions,
          lipSyncEnabled: this._lipsync === true,
          posture: this._motionManager.getCurrentPriority() > LAppDefine.PriorityIdle
            ? null : audioSignals.posture,
          lipSyncActive: audioSignals.lipSyncActive,
          lipSyncIntensity: audioSignals.lipSyncIntensity,
          mouthRound: audioSignals.mouthRound,
          mouthWide: audioSignals.mouthWide,
          lipSyncParameterIds: this._lipSyncIds,
        });
        parameterMixerFailure = frameResult.failure;
        const plan = this._directParameterPlanState;
        if (plan && !parameterMixerFailure) {
          const elapsed = plan.presentationElapsedMs;
          for (const p of frameResult.parameters) {
            if (plan.presentation.firstSpeechPostureMs === null &&
                p.contributions.some(c => c.owner === "speech_posture" && c.weight > 0)) {
              plan.presentation.firstSpeechPostureMs = elapsed;
            }
            if (!p.contributions.some(c => c.owner === "direct_plan" && c.weight > 0)) continue;
            const previous = plan.observedValues.get(p.parameterIndex) ?? p.baseValue;
            if (!plan.observedValues.has(p.parameterIndex)) plan.observedValues.set(p.parameterIndex, previous);
            if (p.range > 0 && Math.abs(p.value - previous) >= p.range * 0.01) {
              plan.observedValues.set(p.parameterIndex, p.value);
              plan.presentation.firstGuidedChangeMs ??= elapsed;
              plan.presentation.lastGuidedChangeMs = elapsed;
            }
          }
        }
        if (frameResult.directPlanReleased) {
          console.info("[LAppModel] Direct parameter plan released after parameter mixing.");
          this.stopDirectParameterPlan("", "completed");
        }
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        parameterMixerFailure = {
          owner: "mixed",
          reason: `parameter_mixer_frame_exception:${message || "unknown_error"}`,
        };
        console.error("[LAppModel] Active parameter frame execution failed.", error);
      }
      live2dFrameMetrics.record("parameter_mixing", performance.now() - parameterMixStartedAt);
      if (parameterMixerFailure) this.handleParameterMixerFailure(parameterMixerFailure);
      const simulationStartedAt = performance.now();
      // 物理演算の設定
      if (this._physics != null) {
        const physicsStartedAt = performance.now();
        const scalePhysicsResponse = this.capturePhysicsResponseBaseline();
        this._physics.evaluate(this._model, deltaTimeSeconds);
        if (scalePhysicsResponse) {
          this.applyPhysicsResponseScale();
        }
        live2dFrameMetrics.record("physics", performance.now() - physicsStartedAt);
      }

      // ポーズの設定
      if (this._pose != null) {
        const poseStartedAt = performance.now();
        this._pose.updateParameters(this._model, deltaTimeSeconds);
        live2dFrameMetrics.record("pose", performance.now() - poseStartedAt);
      }

      const commitFailure = this._activeParameterRuntime.commitFrame(this._model);
      if (commitFailure) this.handleParameterMixerFailure(commitFailure);

      const cubismModelUpdateStartedAt = performance.now();
      this._model.update();
      live2dFrameMetrics.record(
        "cubism_model_update",
        performance.now() - cubismModelUpdateStartedAt,
      );
      live2dFrameMetrics.record("simulation", performance.now() - simulationStartedAt);
      live2dFrameMetrics.record("model_update", performance.now() - updateStartedAt);
    } finally {
      this._activeParameterRuntime.endFrame(this._model);
    }
  }

  private handleParameterMixerFailure(
    failure: ActiveParameterFrameFailure,
  ): void {
    console.error("[LAppModel] Active parameter frame rejected.", {
      owner: failure.owner,
      reason: failure.reason,
    });
    if (failure.owner !== "lip_sync" && this.hasActiveDirectParameterPlan()) {
      this.stopDirectParameterPlan(failure.reason, "failed");
    }
    if (failure.owner === "lip_sync") {
      this._activeParameterRuntime.disableLipSync(failure.reason);
    } else if (failure.owner === "mixed") {
      this._activeParameterRuntime.failActiveSource(failure.reason);
    }
  }

  public setPhysicsResponseScale(scale: number): void {
    if (!Number.isFinite(scale) || scale <= 0) {
      throw new RangeError("physics_response_scale_invalid");
    }
    this._physicsResponseScale = scale;
  }

  public setPhysicsResponseProtectedParameterIds(
    parameterIds: readonly string[],
  ): void {
    this._physicsResponseProtectedParameterIds = new Set(
      parameterIds
        .filter((parameterId) => typeof parameterId === "string")
        .map((parameterId) => parameterId.trim())
        .filter(Boolean),
    );
    this.refreshPhysicsResponseParameterIndices();
  }

  private configurePhysicsResponseParameterIds(
    physicsJsonBuffer: ArrayBuffer,
    size: number,
  ): void {
    const physicsJson = new CubismPhysicsJson(physicsJsonBuffer, size);
    const inputParameterIds = new Set<string>();
    const outputParameterIds = new Set<string>();
    try {
      for (
        let settingIndex = 0;
        settingIndex < physicsJson.getSubRigCount();
        settingIndex += 1
      ) {
        for (
          let inputIndex = 0;
          inputIndex < physicsJson.getInputCount(settingIndex);
          inputIndex += 1
        ) {
          inputParameterIds.add(
            physicsJson.getInputSourceId(settingIndex, inputIndex).getString().s,
          );
        }
        for (
          let outputIndex = 0;
          outputIndex < physicsJson.getOutputCount(settingIndex);
          outputIndex += 1
        ) {
          outputParameterIds.add(
            physicsJson.getOutputDestinationId(settingIndex, outputIndex).getString().s,
          );
        }
      }
    } finally {
      physicsJson.release();
    }
    this._physicsInputParameterIds = inputParameterIds;
    this._physicsOutputParameterIds = outputParameterIds;
    this.refreshPhysicsResponseParameterIndices();
  }

  private refreshPhysicsResponseParameterIndices(): void {
    if (!this._model) {
      this._physicsResponseParameterIndices = [];
      this._physicsResponseBaselineValues = new Float32Array(0);
      return;
    }

    const idManager = CubismFramework.getIdManager();
    const indices: number[] = [];
    for (const parameterId of this._physicsOutputParameterIds) {
      if (
        this._physicsInputParameterIds.has(parameterId)
        || this._physicsResponseProtectedParameterIds.has(parameterId)
      ) {
        continue;
      }
      const parameterIndex = this._model.getParameterIndex(
        idManager.getId(parameterId),
      );
      if (this.isParameterIndexWritable(parameterIndex)) {
        indices.push(parameterIndex);
      }
    }
    this._physicsResponseParameterIndices = indices;
    this._physicsResponseBaselineValues = new Float32Array(indices.length);
  }

  private capturePhysicsResponseBaseline(): boolean {
    if (
      this._physicsResponseScale === 1
      || this._physicsResponseParameterIndices.length === 0
    ) {
      return false;
    }
    for (
      let index = 0;
      index < this._physicsResponseParameterIndices.length;
      index += 1
    ) {
      this._physicsResponseBaselineValues[index] = this._model.getParameterValueByIndex(
        this._physicsResponseParameterIndices[index],
      );
    }
    return true;
  }

  private applyPhysicsResponseScale(): void {
    for (
      let index = 0;
      index < this._physicsResponseParameterIndices.length;
      index += 1
    ) {
      const parameterIndex = this._physicsResponseParameterIndices[index];
      const valueBeforePhysics = this._physicsResponseBaselineValues[index];
      const valueAfterPhysics = this._model.getParameterValueByIndex(parameterIndex);
      this._model.setParameterValueByIndex(
        parameterIndex,
        valueBeforePhysics
          + (valueAfterPhysics - valueBeforePhysics) * this._physicsResponseScale,
      );
    }
  }

  public stopAmbientMotion(): void {
    const isIdleMotion =
      this._motionManager.getCurrentPriority() === LAppDefine.PriorityIdle
      || this._motionManager.getReservePriority() === LAppDefine.PriorityIdle;
    if (isIdleMotion) {
      this.stopMotion("ambient_motion_disabled");
    }
  }

  public stopMotion(reason = "motion_stopped"): void {
    console.info("[LAppModel] motion resource stop requested.", {
      reason,
      activeHandle: this._activeMotionResourceHandle,
      hasActiveLifecycleOwner: this._activeMotionResourceStop !== null,
    });
    const activeStop = this._activeMotionResourceStop;
    this._activeMotionResourceStop = null;
    this._activeMotionResourceHandle = InvalidMotionQueueEntryHandleValue;
    this._activeMotionResourceFinish = null;
    this._activeMotionResourceClockReader = null;
    this._activeMotionResourceClockElapsedMs = null;
    this._activeMotionResourceFirstFrameLogged = false;
    const stopErrors: unknown[] = [];
    try {
      this._motionManager.stopAllMotions();
    } catch (error) {
      console.error("[LAppModel] motion manager stop failed.", error);
      stopErrors.push(error);
    }
    try {
      this._motionManager.setReservePriority(0);
    } catch (error) {
      console.error("[LAppModel] motion priority reset failed.", error);
      stopErrors.push(error);
    }
    try {
      activeStop?.(reason);
    } catch (error) {
      console.error("[LAppModel] motion resource terminal callback failed.", error);
      stopErrors.push(error);
    }
    if (stopErrors.length > 0) {
      throw stopErrors[0];
    }
  }

  /**
   * 引数で指定したモーションの再生を開始する
   * @param group モーショングループ名
   * @param no グループ内の番号
   * @param priority 優先度
   * @param onFinishedMotionHandler モーション再生終了時に呼び出されるコールバック関数
   * @return 開始したモーションの識別番号を返す。個別のモーションが終了したか否かを判定するisFinished()の引数で使用する。開始できない時は[-1]
   */
  public startMotion(
    group: string,
    no: number,
    priority: number,
    callbacks?: MotionResourceLifecycleCallbacks | FinishedMotionCallback
  ): CubismMotionQueueEntryHandle {
    const lifecycleCallbacks: MotionResourceLifecycleCallbacks | undefined = typeof callbacks === "function"
      ? { onFinished: () => callbacks(motion) }
      : callbacks;
    let terminalSettled = false;
    let activeStop: ((reason: string) => void) | null = null;
    const notifyLifecycle = (
      phase: "started" | "finished" | "failed" | "interrupted",
      notify: (() => void) | undefined,
    ): void => {
      try {
        notify?.();
      } catch (error) {
        console.error(`[LAppModel] motion resource ${phase} observer failed.`, error);
      }
    };
    const clearOwnedMotionResourceState = () => {
      if (!activeStop || this._activeMotionResourceStop !== activeStop) {
        return;
      }
      this._activeMotionResourceStop = null;
      this._activeMotionResourceHandle = InvalidMotionQueueEntryHandleValue;
      this._activeMotionResourceFinish = null;
      this.clearMotionResourceClock();
    };
    const finish = () => {
      if (terminalSettled) {
        return;
      }
      terminalSettled = true;
      clearOwnedMotionResourceState();
      notifyLifecycle("finished", lifecycleCallbacks?.onFinished);
    };
    const fail = (reason: string) => {
      if (terminalSettled) {
        return;
      }
      terminalSettled = true;
      clearOwnedMotionResourceState();
      notifyLifecycle("failed", () => lifecycleCallbacks?.onFailed?.(reason));
    };
    this._motionStartError = "";
    console.info("[LAppModel] motion resource start entered.", {
      group,
      index: no,
      priority,
      state: this._state,
      modelAvailable: this._model !== null,
      loadedMotionCount: this._motionCount,
      totalMotionCount: this._allMotionCount,
    });
    if (this._released) {
      this._motionStartError = "motion_model_released";
      console.warn("[LAppModel] motion resource start rejected.", {
        group,
        index: no,
        reason: this._motionStartError,
      });
      fail(this._motionStartError);
      return InvalidMotionQueueEntryHandleValue;
    }
    if (!this._model || !this._motionManager || this._state !== LoadStep.CompleteSetup) {
      this._motionStartError = "motion_model_not_ready";
      console.warn("[LAppModel] motion resource start rejected.", {
        group,
        index: no,
        reason: this._motionStartError,
        state: this._state,
        modelAvailable: this._model !== null,
        motionManagerAvailable: this._motionManager !== null,
      });
      fail(this._motionStartError);
      return InvalidMotionQueueEntryHandleValue;
    }
    const requestedClockReader = lifecycleCallbacks?.playbackClockReader;
    const clockOriginMs = requestedClockReader?.getElapsedMs() ?? null;
    if (requestedClockReader && (clockOriginMs === null || !Number.isFinite(clockOriginMs))) {
      this._motionStartError = "motion_resource_clock_unavailable";
      console.warn("[LAppModel] motion resource start rejected.", {
        group,
        index: no,
        reason: this._motionStartError,
      });
      fail(this._motionStartError);
      return InvalidMotionQueueEntryHandleValue;
    }

    const name = `${group}_${no}`;
    const motion = this._motions.getValue(name) as CubismMotion;
    if (motion == null) {
      this._motionStartError = `motion_not_loaded:${name}`;
      console.warn("[LAppModel] motion resource start rejected.", {
        group,
        index: no,
        name,
        reason: this._motionStartError,
      });
      fail(this._motionStartError);
      return InvalidMotionQueueEntryHandleValue;
    }

    // Add a log specifically when trying to start a tap motion (which uses priority 3)
    if (priority === 3 && LAppDefine.DebugLogEnable) {
      console.log(`[APP] startMotion: Attempting to start tap motion. Group: '${group}', Index: ${no}`);
    }

    // A player replacement may take the foreground at the same priority.
    // Keep the old queue playing until Cubism admits and starts the new resource.
    const replaceCurrent = Boolean(requestedClockReader
      && (this._activeMotionResourceClockReader || this._directParameterPlanState));
    if (priority == LAppDefine.PriorityForce) {
      this._motionManager.setReservePriority(priority);
    } else if (!this._motionManager.reserveMotion(priority, replaceCurrent)) {
      if (this._debugMode) {
        LAppPal.printMessage("[APP]can't start motion.");
      }
      this._motionStartError = "motion_priority_rejected";
      console.warn("[LAppModel] motion resource start rejected.", {
        group,
        index: no,
        priority,
        currentPriority: this._motionManager.getCurrentPriority(),
        reservePriority: this._motionManager.getReservePriority(),
        reason: this._motionStartError,
      });
      fail(this._motionStartError);
      return InvalidMotionQueueEntryHandleValue;
    }

    activeStop = (reason: string) => {
      if (terminalSettled) {
        return;
      }
      terminalSettled = true;
      clearOwnedMotionResourceState();
      notifyLifecycle(
        "interrupted",
        () => lifecycleCallbacks?.onInterrupted?.(reason),
      );
    };

    if (LAppDefine.DebugLogEnable) {
      console.log(`[APP] startMotion: Starting preloaded motion '${name}'.`);
    }
    const handle = this._motionManager.startMotionPriority(
      motion,
      false,
      priority,
    );
    if (handle === InvalidMotionQueueEntryHandleValue) {
      this._motionStartError = "motion_start_rejected";
      if (this._motionManager.getReservePriority() === priority) {
        this._motionManager.setReservePriority(0);
      }
      console.warn("[LAppModel] motion resource start rejected.", {
        group,
        index: no,
        priority,
        handle,
        reason: this._motionStartError,
      });
      fail(this._motionStartError);
    } else {
      const previousActiveStop = this._activeMotionResourceStop;
      previousActiveStop?.("motion_replaced");
      this._activeMotionResourceStop = activeStop;
      this._activeMotionResourceHandle = handle;
      this._activeMotionResourceFinish = finish;
      this._activeMotionResourceFirstFrameLogged = false;
      this._activeMotionResourceClockReader = requestedClockReader ?? null;
      this._activeMotionResourceClockElapsedMs = clockOriginMs;
      if (requestedClockReader) this.releaseDirectParameterPlan();
      console.info("[LAppModel] motion resource lifecycle started.", {
        group, index: no, priority, handle, elapsedMs: clockOriginMs, state: this._state,
      });
      notifyLifecycle("started", lifecycleCallbacks?.onStarted);
    }
    return handle;
  }

  public getMotionStartError(): string {
    return this._motionStartError || "";
  }

  /**
   * ランダムに選ばれたモーションの再生を開始する。
   * @param group モーショングループ名
   * @param priority 優先度
   * @param onFinishedMotionHandler モーション再生終了時に呼び出されるコールバック関数
   * @return 開始したモーションの識別番号を返す。個別のモーションが終了したか否かを判定するisFinished()の引数で使用する。開始できない時は[-1]
   */
  public startRandomMotion(
    group: string,
    priority: number,
    onFinishedMotionHandler?: FinishedMotionCallback
  ): CubismMotionQueueEntryHandle {
    if (LAppDefine.DebugLogEnable) {
      console.log(`[APP] startRandomMotion called. Group: '${group}', Priority: ${priority}`);
    }
    if (this._modelSetting.getMotionCount(group) == 0) {
      if (LAppDefine.DebugLogEnable) {
         console.warn(`[APP] startRandomMotion: No motions found in group '${group}'`);
      }
      return InvalidMotionQueueEntryHandleValue;
    }

    const no: number = Math.floor(
      Math.random() * this._modelSetting.getMotionCount(group)
    );

    if (LAppDefine.DebugLogEnable) {
      console.log(`[APP] startRandomMotion: Selected random index ${no} from group '${group}'`);
    }

    return this.startMotion(group, no, priority, onFinishedMotionHandler);
  }

  /**
   * 引数で指定した表情モーションをセットする
   *
   * @param expressionId 表情モーションのID
   */
  public setExpression(expressionId: string): boolean {
    this._expressionStartError = '';
    const motion: ACubismMotion = this._expressions.getValue(expressionId);

    if (this._debugMode) {
      LAppPal.printMessage(`[APP]expression: [${expressionId}]`);
    }

    if (motion != null) {
      const handle = this._expressionManager.startMotionPriority(
        motion,
        false,
        LAppDefine.PriorityForce
      );
      if (handle === InvalidMotionQueueEntryHandleValue) {
        this._expressionStartError = 'expression_start_rejected';
        return false;
      }
      return true;
    } else {
      this._expressionStartError = 'expression_not_found';
      if (this._debugMode) {
        LAppPal.printMessage(`[APP]expression[${expressionId}] is null`);
      }
      return false;
    }
  }

  private resolveMotionResourceDeltaTime(renderDeltaTimeSeconds: number): number {
    const reader = this._activeMotionResourceClockReader;
    if (!reader) {
      return renderDeltaTimeSeconds;
    }
    const elapsedMs = reader.getElapsedMs();
    if (elapsedMs === null || !Number.isFinite(elapsedMs)) {
      this.stopMotion("motion_resource_clock_unavailable");
      return 0;
    }
    const previousElapsedMs = this._activeMotionResourceClockElapsedMs ?? elapsedMs;
    if (elapsedMs <= previousElapsedMs) {
      return 0;
    }
    this._activeMotionResourceClockElapsedMs = elapsedMs;
    return (elapsedMs - previousElapsedMs) / 1000;
  }

  private resolveMotionResourceSource(): string {
    if (!this._motionManager || this._motionManager.isFinished()) {
      return "model_base";
    }
    const handle = this._activeMotionResourceHandle;
    return handle === InvalidMotionQueueEntryHandleValue
      ? "motion_resource:untracked"
      : `motion_resource:${handle}`;
  }

  private captureParameterValues(
    model: CubismModel,
    target: Float32Array,
  ): Float32Array {
    const parameterCount = model.getParameterCount();
    const values = target.length === parameterCount
      ? target
      : new Float32Array(parameterCount);
    model.copyParameterFrameValuesTo(values);
    return values;
  }

  private completeActiveMotionResourceIfFinished(): void {
    const handle = this._activeMotionResourceHandle;
    const finish = this._activeMotionResourceFinish;
    if (
      handle === InvalidMotionQueueEntryHandleValue
      || !finish
      || !this._motionManager.isFinishedByHandle(handle)
    ) {
      return;
    }
    console.info("[LAppModel] motion resource reached terminal frame.", {
      handle,
      currentPriority: this._motionManager.getCurrentPriority(),
      reservePriority: this._motionManager.getReservePriority(),
    });
    finish();
  }

  private clearMotionResourceClock(): void {
    this._activeMotionResourceClockReader = null;
    this._activeMotionResourceClockElapsedMs = null;
    this._activeMotionResourceFirstFrameLogged = false;
  }

  public stopExpression(): void {
    this._expressionManager.fadeOutAllMotions();
  }

  public getExpressionStartError(): string {
    return this._expressionStartError;
  }

  /**
   * ランダムに選ばれた表情モーションをセットする
   */
  public setRandomExpression(): void {
    if (this._directParameterPlanState || this._expressions.getSize() == 0) {
      return;
    }

    const no: number = Math.floor(Math.random() * this._expressions.getSize());

    for (let i = 0; i < this._expressions.getSize(); i++) {
      if (i == no) {
        const name: string = this._expressions._keyValues[i].first;
        if (this.setExpression(name)) {
          this._tapExpressionExpiresAtSeconds = this._userTimeSeconds + 3;
        }
        return;
      }
    }
  }

  /**
   * イベントの発火を受け取る
   */
  public motionEventFired(eventValue: csmString): void {
    CubismLogInfo("{0} is fired on LAppModel!!", eventValue.s);
  }

  /**
   * 当たり判定テスト
   * 指定ＩＤの頂点リストから矩形を計算し、座標をが矩形範囲内か判定する。
   *
   * @param hitArenaName  当たり判定をテストする対象のID
   * @param x             判定を行うX座標
   * @param y             判定を行うY座標
   */
  public hitTest(hitArenaName: string, x: number, y: number): boolean {
    // 透明時は当たり判定無し。
    if (this._opacity < 1) {
      return false;
    }

    const count: number = this._modelSetting.getHitAreasCount();

    for (let i = 0; i < count; i++) {
      if (this._modelSetting.getHitAreaName(i) == hitArenaName) {
        const drawId: CubismIdHandle = this._modelSetting.getHitAreaId(i);
        return this.isHit(drawId, x, y);
      }
    }

    return false;
  }

  /**
   * Test if a point hits any part of the model's defined hit areas.
   * @param x X coordinate to test
   * @param y Y coordinate to test
   * @returns The name of the hit area if hit, otherwise null.
   */
  public anyhitTest(x: number, y: number): string | null {
    // If opacity is less than 1, no hit detection
    if (this._opacity < 1) {
      return null;
    }

    const count: number = this._modelSetting.getHitAreasCount();

    for (let i = 0; i < count; i++) {
      const drawId: CubismIdHandle = this._modelSetting.getHitAreaId(i);
      const hit = this.isHit(drawId, x, y);
      if (hit) {
        // Get the CubismIdHandle for the hit area
        const hitAreaIdHandle = this._modelSetting.getHitAreaId(i);
        
        // Attempt to access the string via the internal _id.s structure
        // Accessing private members like this is generally discouraged but necessary if no public API exists
        const idString = (hitAreaIdHandle as any)?._id?.s; // Cast to any to bypass potential type errors

        // Debug log for hit area detection
        if (LAppDefine.DebugLogEnable) {
          console.log(`[APP] anyhitTest: Hit detected. ID Handle:`, hitAreaIdHandle, ` Extracted ID String: ${idString}`);
        }
        // Return the ID string which should match the tapMotions keys
        return idString || null; // Return the extracted string, or null if it failed
      }
    }
    // Debug log if no hit area detected
    if (LAppDefine.DebugLogEnable) {
       // console.log(`[APP] anyhitTest: No specific hit area detected.`);
    }
    return null; // No hit area was hit
  }

  /**
   * Load motions for the model
   * @param group Motion group name
   */
  public preLoadMotionGroup(group: string): void {
    for (let i = 0; i < this._modelSetting.getMotionCount(group); i++) {
      const motionFileName = this._modelSetting.getMotionFileName(group, i);

      // ex) idle_0
      const name = `${group}_${i}`;
      if (this._debugMode) {
        LAppPal.printMessage(
          `[APP]load motion: ${motionFileName} => [${name}]`
        );
      }

      this.fetchRequiredArrayBuffer(`${this._modelHomeDir}${motionFileName}`)
        .then((arrayBuffer) => {
          const tmpMotion: CubismMotion = this.loadMotion(
            arrayBuffer,
            arrayBuffer.byteLength,
            name
          );

          if (tmpMotion == null) {
            throw new Error(`Failed to decode motion ${motionFileName}`);
          }

          let fadeTime = this._modelSetting.getMotionFadeInTimeValue(
            group,
            i
          );
          if (fadeTime >= 0.0) {
            tmpMotion.setFadeInTime(fadeTime);
          }

          fadeTime = this._modelSetting.getMotionFadeOutTimeValue(group, i);
          if (fadeTime >= 0.0) {
            tmpMotion.setFadeOutTime(fadeTime);
          }
          tmpMotion.setEffectIds(this._eyeBlinkIds, this._lipSyncIds);

          if (this._motions.getValue(name) != null) {
            ACubismMotion.delete(this._motions.getValue(name));
          }

          this._motions.setValue(name, tmpMotion);

          this._motionCount++;
          this.completeMotionLoadingIfReady();
        })
        .catch((error) => {
          this._updating = false;
          this._initialized = false;
          this.failModelLoad("live2d_motion_load_failed", error);
        });
    }
  }

  private completeMotionLoadingIfReady(): void {
    if (
      this._state !== LoadStep.WaitLoadMotion
      && this._state !== LoadStep.LoadMotion
    ) {
      return;
    }

    if (this._motionCount < this._allMotionCount) {
      return;
    }

    this._state = LoadStep.LoadTexture;

    // 全てのモーションを停止する
    this._motionManager.stopAllMotions();

    this._updating = false;
    this._initialized = true;

    this.createRenderer();
    this.configureModelMasking();
    this.setupTextures();
    this.getRenderer().startUp(gl);
  }

  /**
   * すべてのモーションデータを解放する。
   */
  public releaseMotions(): void {
    this._motions.clear();
  }

  /**
   * 全ての表情データを解放する。
   */
  public releaseExpressions(): void {
    this._expressions.clear();
  }

  /**
   * モデルを描画する処理。モデルを描画する空間のView-Projection行列を渡す。
   */
  public doDraw(): void {
    if (this._model == null) return;

    // キャンバスサイズを渡す
    const viewport: number[] = [0, 0, canvas.width, canvas.height];

    this.getRenderer().setRenderState(frameBuffer, viewport);
    this.getRenderer().drawModel();
  }

  /**
   * モデルを描画する処理。モデルを描画する空間のView-Projection行列を渡す。
   */
  public draw(matrix: CubismMatrix44): void {
    if (this._model == null) {
      return;
    }

    // 各読み込み終了後
    if (this._state == LoadStep.CompleteSetup) {
      matrix.multiplyByMatrix(this._modelMatrix);

      this.getRenderer().setMvpMatrix(matrix);

      this.doDraw();
    }
  }

  public async hasMocConsistencyFromFile() {
    CSM_ASSERT(this._modelSetting.getModelFileName().localeCompare(``));

    // CubismModel
    if (this._modelSetting.getModelFileName() != "") {
      const modelFileName = this._modelSetting.getModelFileName();

      const response = await fetch(`${this._modelHomeDir}${modelFileName}`);
      const arrayBuffer = await response.arrayBuffer();

      this._consistency = CubismMoc.hasMocConsistency(arrayBuffer);

      if (!this._consistency) {
        CubismLogInfo("Inconsistent MOC3.");
      } else {
        CubismLogInfo("Consistent MOC3.");
      }

      return this._consistency;
    } else {
      LAppPal.printMessage("Model data does not exist.");
    }
  }

  /**
   * Test if a point hits the model's rendered area
   * This is a fallback method when no hit areas are defined
   * @param x X coordinate to test
   * @param y Y coordinate to test
   */
  public isHitOnModel(x: number, y: number): boolean {
    // Skip if model is transparent
    if (this._opacity < 1) {
      return false;
    }

    // Get drawable count
    const drawableCount = this._model.getDrawableCount();
    
    // Get model matrix
    const matrix = this._modelMatrix.getArray();
    
    // Calculate determinant
    const det = 
      matrix[0] * matrix[5] - 
      matrix[1] * matrix[4];
    
    if (Math.abs(det) < 0.0001) {
      return false; // Matrix is not invertible
    }

    // Calculate inverse matrix elements
    const invDet = 1.0 / det;
    const invMatrix = {
      a: matrix[5] * invDet,
      b: -matrix[1] * invDet,
      c: -matrix[4] * invDet,
      d: matrix[0] * invDet,
      tx: (matrix[4] * matrix[13] - matrix[5] * matrix[12]) * invDet,
      ty: (matrix[1] * matrix[12] - matrix[0] * matrix[13]) * invDet
    };
    
    // Transform point
    const transformedPoint = {
      x: x * invMatrix.a + y * invMatrix.c + invMatrix.tx,
      y: x * invMatrix.b + y * invMatrix.d + invMatrix.ty
    };

    // Check each drawable area
    for (let i = 0; i < drawableCount; i++) {
      // Skip if drawable is not visible
      if (!this._model.getDrawableDynamicFlagIsVisible(i)) {
        continue;
      }

      // Get drawable vertex positions
      const vertices = this._model.getDrawableVertices(i);
      
      // Calculate bounds
      let minX = vertices[0];
      let minY = vertices[1];
      let maxX = vertices[0];
      let maxY = vertices[1];

      for (let j = 2; j < vertices.length; j += 2) {
        const vx = vertices[j];
        const vy = vertices[j + 1];
        minX = Math.min(minX, vx);
        minY = Math.min(minY, vy);
        maxX = Math.max(maxX, vx);
        maxY = Math.max(maxY, vy);
      }

      // Check if point is inside bounds
      if (
        transformedPoint.x >= minX &&
        transformedPoint.x <= maxX &&
        transformedPoint.y >= minY &&
        transformedPoint.y <= maxY
      ) {
        return true;
      }
    }

    return false;
  }

  /**
   * Performs a hit test with fallback if the first one fails.
   * 
   * @param x - X coordinate to test
   * @param y - Y coordinate to test
   * @returns boolean indicating if any hit was detected
   */
  public anyHitTestWithFallback(x: number, y: number): boolean {
    // First check named hit areas
    const hitAreaName = this.anyhitTest(x, y);
    
    // If a hit area was found, return true, otherwise fall back to general hit test
    return hitAreaName !== null || this.isHitOnModel(x, y);
  }

  /**
   * Starts a tap motion based on the hit area and configuration.
   * @param hitAreaName The name of the hit area that was tapped, or null if no specific area was hit
   * @param tapMotionsConfig The tap motion configuration from modelInfo
   */
  public startTapMotion(hitAreaName: string | null, tapMotionsConfig: any): void {
    if (LAppDefine.DebugLogEnable) {
      console.log(`[APP] startTapMotion called. Hit area: ${hitAreaName}`);
    }

    if (!tapMotionsConfig || Object.keys(tapMotionsConfig).length === 0) {
      if (LAppDefine.DebugLogEnable) {
        console.log('[APP] No tap motions configured.');
      }
      return;
    }

    let motionsToConsider: { [key: string]: number } = {};
    let areaSpecificHit = false;

    // 1. Check if a specific, configured hit area was tapped
    if (hitAreaName && tapMotionsConfig[hitAreaName]) {
      motionsToConsider = tapMotionsConfig[hitAreaName];
      areaSpecificHit = true;
      if (LAppDefine.DebugLogEnable) {
        console.log(`[APP] startTapMotion: Using motions for specific area: ${hitAreaName}`, motionsToConsider);
      }
    }

    // 2. If no specific area hit OR the hit area has no config, combine all motions with weight summation
    if (!areaSpecificHit) {
      motionsToConsider = {};
      Object.values(tapMotionsConfig).forEach((areaMotions: any) => {
        for (const [motionName, weight] of Object.entries(areaMotions)) {
          if (motionsToConsider[motionName]) {
            motionsToConsider[motionName] += Number(weight);
          } else {
            motionsToConsider[motionName] = Number(weight);
          }
        }
      });
      if (LAppDefine.DebugLogEnable) {
        console.log('[APP] startTapMotion: Using combined motions:', motionsToConsider);
      }
    }

    // 3. Check if there are any motions to play
    if (Object.keys(motionsToConsider).length === 0) {
      if (LAppDefine.DebugLogEnable) {
        console.log('[APP] startTapMotion: No motions found to consider.');
      }
      return;
    }

    // 4. Weighted random selection
    const motionGroups = Object.keys(motionsToConsider);
    const weights = Object.values(motionsToConsider).map(Number);
    const totalWeight = weights.reduce((sum, w) => sum + (isNaN(w) ? 0 : w), 0);

    if (LAppDefine.DebugLogEnable) {
      console.log(`[APP] startTapMotion: Motion groups: ${motionGroups}, Weights: ${weights}, Total weight: ${totalWeight}`);
    }

    if (totalWeight <= 0) {
      if (LAppDefine.DebugLogEnable) {
        console.log('[APP] startTapMotion: Total weight is zero or invalid.');
      }
      return;
    }

    let random = Math.random() * totalWeight;
    let selectedGroupName: string | null = null;

    for (let i = 0; i < motionGroups.length; i++) {
      const weight = isNaN(weights[i]) ? 0 : weights[i];
      if (random < weight) {
        selectedGroupName = motionGroups[i];
        break;
      }
      random -= weight;
    }

    if (LAppDefine.DebugLogEnable) {
      console.log(`[APP] startTapMotion: Selected group: ${selectedGroupName}`);
    }

    // 5. Play the selected motion group
    if (selectedGroupName !== null) {
      // Use PriorityForce (3) to ensure the motion plays
      this.startRandomMotion(selectedGroupName, 3);
    } else {
      if (LAppDefine.DebugLogEnable) {
        console.log('[APP] startTapMotion: Could not select a motion group.');
      }
    }
  }

  /**
   * Play the local response for a completed pointer tap.
   *
   * Pointer interaction is a renderer concern. It must stay local and must
   * never create a conversation turn or replace an active conversation plan.
   */
  public triggerPointerTap(hitAreaName: string | null): boolean {
    if (this._directParameterPlanState) {
      return false;
    }

    const expressionCandidates = ["MouseClick", "Click", "Touch"];
    for (const expressionId of expressionCandidates) {
      if (this.setExpression(expressionId)) {
        this._tapExpressionExpiresAtSeconds = this._userTimeSeconds + 1.5;
        return true;
      }
    }

    if (hitAreaName === LAppDefine.HitAreaNameBody || hitAreaName === null) {
      const motionHandle = this.startRandomMotion(
        LAppDefine.MotionGroupTapBody,
        LAppDefine.PriorityNormal,
      );
      if (motionHandle !== InvalidMotionQueueEntryHandleValue) {
        return true;
      }
    }

    return false;
  }

  public startIdleParameterPlan(
    plan: DirectParameterPlanInput,
    actionId?: string,
    source?: string | null,
    onTerminal?: IdleParameterPlanTerminalCallback,
    playbackClockReader?: NonNullable<DirectParameterPlanStartOptions["playbackClockReader"]>,
  ): boolean {
    if (!this._model || this._state !== LoadStep.CompleteSetup || plan.resource) return false;
    const candidate = this.buildDirectParameterPlanState(
      prepareDirectParameterExecution(plan), "idle", undefined,
      playbackClockReader ?? { getElapsedMs: () => null },
    );
    if (!candidate.ok) return false;
    return this._activeParameterRuntime.startIdlePlan(
      candidate.state,
      actionId,
      source ?? undefined,
      onTerminal,
    );
  }

  public releaseIdleParameterPlan(actionId?: string, reason?: string): void {
    this._activeParameterRuntime.releaseIdlePlan(actionId, reason);
  }

  public startBodyMotionTrack(track: BodyMotionPlaybackTrack): boolean {
    const resolved = this.resolveBodyMotionTrack(track);
    if (!resolved) {
      return false;
    }
    if (!this._activeParameterRuntime.canStartBodyMotionTrack(resolved)) {
      this._bodyMotionTrackError = "body_motion_track_active";
      return false;
    }
    const started = this._activeParameterRuntime.startBodyMotionTrack(resolved);
    this._bodyMotionTrackError = started ? "" : "body_motion_track_start_failed";
    return started;
  }

  public canStartBodyMotionTrack(track: BodyMotionPlaybackTrack): boolean {
    const resolved = this.resolveBodyMotionTrack(track);
    if (!resolved) {
      return false;
    }
    const canStart = this._activeParameterRuntime.canStartBodyMotionTrack(resolved);
    this._bodyMotionTrackError = canStart ? "" : "body_motion_track_active";
    return canStart;
  }

  private resolveBodyMotionTrack(track: BodyMotionPlaybackTrack): ActiveBodyMotionTrack | null {
    if (!this._model) {
      this._bodyMotionTrackError = "live2d_model_unavailable";
      return null;
    }
    if (this._state !== LoadStep.CompleteSetup) {
      this._bodyMotionTrackError = "live2d_model_not_ready";
      return null;
    }
    if (!track || typeof track !== "object" || Array.isArray(track)) {
      this._bodyMotionTrackError = "body_motion_track_invalid";
      return null;
    }
    if (
      typeof track.track_id !== "string"
      || !track.track_id.trim()
    ) {
      this._bodyMotionTrackError = "body_motion_track_identity_invalid";
      return null;
    }
    if (track.fps !== 20) {
      this._bodyMotionTrackError = "body_motion_track_fps_invalid";
      return null;
    }
    if (track.frame_count !== 40) {
      this._bodyMotionTrackError = "body_motion_track_frame_count_invalid";
      return null;
    }
    if (
      !Array.isArray(track.channels)
      || track.channels.length === 0
      || track.channels.length > this._model.getParameterCount()
    ) {
      this._bodyMotionTrackError = "body_motion_track_channels_invalid";
      return null;
    }
    if (
      track.channels.some((channel) => (
        !channel
        || typeof channel !== "object"
        || Array.isArray(channel)
        || typeof channel.axis_id !== "string"
        || !channel.axis_id.trim()
        || typeof channel.parameter_id !== "string"
        || !channel.parameter_id.trim()
        || !Number.isFinite(channel.weight)
        || channel.weight <= 0
        || channel.weight > 1
        || !Array.isArray(channel.values)
        || channel.values.length !== track.frame_count
      ))
    ) {
      this._bodyMotionTrackError = "body_motion_track_channel_invalid";
      return null;
    }
    const parameterIndices = new Set<number>();
    const channels: ActiveBodyMotionTrack["channels"] = [];
    for (const channel of track.channels) {
      const parameterIndex = this.resolveWritableParameterIndex(channel.parameter_id);
      if (parameterIndex === null) {
        this._bodyMotionTrackError = "body_motion_track_binding_not_permitted";
        return null;
      }
      if (parameterIndices.has(parameterIndex)) {
        this._bodyMotionTrackError = "body_motion_track_parameter_duplicate";
        return null;
      }
      const minimum = this._model.getParameterMinimumValue(parameterIndex);
      const maximum = this._model.getParameterMaximumValue(parameterIndex);
      if (
        !Number.isFinite(minimum)
        || !Number.isFinite(maximum)
        || minimum > maximum
      ) {
        this._bodyMotionTrackError = "body_motion_track_parameter_range_invalid";
        return null;
      }
      if (!channel.values.every(
        (value) => Number.isFinite(value) && value >= minimum && value <= maximum,
      )) {
        this._bodyMotionTrackError = "body_motion_track_values_invalid";
        return null;
      }
      parameterIndices.add(parameterIndex);
      channels.push({
        axisId: channel.axis_id,
        parameterIdRaw: channel.parameter_id,
        parameterIndex,
        weight: channel.weight,
        values: channel.values,
      });
    }
    return {
      trackId: track.track_id,
      fps: track.fps,
      frameCount: track.frame_count,
      playbackClockReader: track.playbackClockReader,
      onComplete: track.onComplete,
      channels,
    };
  }

  public cancelBodyMotionTrack(trackId?: string): void {
    this._activeParameterRuntime.cancelBodyMotionTrack(trackId);
    this._bodyMotionTrackError = "";
  }

  public releaseBodyMotionTrack(trackId?: string): void {
    this._activeParameterRuntime.releaseBodyMotionTrack(trackId);
  }

  public getBodyMotionTrackError(): string {
    return this._bodyMotionTrackError || "";
  }

  public updateDirectParameterStream(runId: string, open: boolean, plan?: DirectParameterPlanInput, fromMs = 0): boolean {
    const active = this._directParameterPlanState;
    if (!active || active.runId !== runId || active.releaseStartedAtMs !== null) return false;
    active.streamOpen = open;
    if (!plan) return true;
    const candidate = this.buildDirectParameterPlanState(
      prepareDirectParameterExecution(plan), runId, active.onTerminal, active.playbackClockReader,
    );
    if (!candidate.ok || candidate.state.expressionId !== active.expressionId) return false;
    const elapsed = Math.max(active.presentationElapsedMs, active.playbackClockReader.getElapsedMs() ?? 0);
    const revision = { fromMs, receivedAtMs: elapsed, scheduledTargets: 0, expiredTargets: 0 };
    for (const binding of candidate.state.semanticBindings) {
      revision.expiredTargets += binding.keyframes.filter(point =>
        point.atMs >= fromMs && point.transitionMs > 0 && point.atMs + point.transitionMs <= elapsed,
      ).length;
      const future = binding.keyframes.filter(point =>
        point.atMs >= fromMs && point.transitionMs > 0 && point.atMs + point.transitionMs > elapsed,
      );
      if (!future.length) continue;
      revision.scheduledTargets += future.length;
      const index = active.semanticBindings.findIndex(item => item.parameterIndex === binding.parameterIndex);
      const current = active.semanticBindings[index];
      const first = future[0];
      if (first.atMs < elapsed) {
        first.transitionMs -= elapsed - first.atMs;
        first.atMs = elapsed;
      }
      if (current?.keyframes.length) {
        current.keyframes.push(...future);
      } else {
        binding.activationAtMs = first.atMs;
        binding.keyframes = [{ atMs: first.atMs, transitionMs: 0,
          value: binding.presentation.initialValue }, ...future];
        if (current) {
          // The first explicit key takes over a previously modulated speech pose.
          binding.presentation.drivenOffset = current.presentation.drivenOffset;
          binding.presentation.velocity = current.presentation.velocity;
          binding.presentation.lastElapsedMs = current.presentation.lastElapsedMs;
          active.semanticBindings[index] = binding;
        } else {
          active.semanticBindings.push(binding);
        }
      }
    }
    (active.presentation.revisions ??= []).push(revision);
    active.timing = candidate.state.timing;
    return true;
  }

  public startDirectParameterPlan(
    plan: DirectParameterPlanInput,
    options: DirectParameterPlanStartOptions = {},
  ): boolean {
    const execution = prepareDirectParameterExecution(plan);
    console.info("[LAppModel] starting direct parameter plan.", {
      state: this._state,
      modelAvailable: this._model !== null,
      mode: plan.mode,
      emotion: plan.emotion_label,
      parameterCount: Array.isArray(plan.parameters) ? plan.parameters.length : 0,
      durationMs: plan.timing?.duration_ms ?? null,
      runId: options.runId ?? null,
    });

    if (!this._model || this._state != LoadStep.CompleteSetup) {
      console.warn("[LAppModel] direct parameter plan rejected: model not ready.", {
        state: this._state,
        modelAvailable: this._model !== null,
      });
      this._directParameterPlanError = "model_not_ready";
      return false;
    }

    const runId = typeof options.runId === "string" && options.runId.trim()
      ? options.runId.trim()
      : `direct-plan-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const onTerminal = typeof options.onTerminal === "function"
      ? options.onTerminal
      : undefined;
    const playbackClockReader = options.playbackClockReader;
    if (!playbackClockReader || typeof playbackClockReader.getElapsedMs !== "function") {
      this._directParameterPlanError = "parameter_plan_clock_missing";
      return false;
    }

    const candidate = this.buildDirectParameterPlanState(
      execution,
      runId,
      onTerminal,
      playbackClockReader,
    );
    if (candidate.ok === false) {
      console.error("[LAppModel] direct parameter plan validation failed.", {
        runId,
        reason: candidate.reason,
        mode: plan.mode,
        emotion: plan.emotion_label,
        parameterCount: Array.isArray(plan.parameters) ? plan.parameters.length : 0,
      });
      this._directParameterPlanError = candidate.reason;
      return false;
    }

    const expressionId = candidate.state.expressionId;
    if (expressionId && !this.setExpression(expressionId)) {
      this._directParameterPlanError = this.getExpressionStartError()
        || `expression_start_failed:${expressionId}`;
      console.error("[LAppModel] direct parameter plan expression start failed.", {
        runId,
        expressionId,
        reason: this._directParameterPlanError,
      });
      return false;
    }
    if (this._tapExpressionExpiresAtSeconds !== null) {
      this._tapExpressionExpiresAtSeconds = null;
      if (!expressionId) this.stopExpression();
    }

    if (this._activeMotionResourceClockReader) this._motionManager.releaseCurrentMotion();
    const previousState = this._directParameterPlanState;
    this._directParameterPlanState = null;
    if (previousState?.expressionId && !expressionId) {
      this.stopExpression();
    }
    if (previousState) {
      // The candidate expression is already active. The replaced plan must not stop it.
      this.emitDirectParameterPlanTerminal(
        previousState,
        "direct_parameter_plan_replaced",
        "stopped",
        false,
      );
    }

    this._directParameterPlanState = candidate.state;
    this._directParameterPlanError = "";
    console.info("[LAppModel] direct parameter plan activated.", {
      runId,
      mode: candidate.state.mode,
      emotion: candidate.state.emotionLabel,
      parameterCount: candidate.state.semanticBindings.length,
      parameterIds: candidate.state.semanticBindings.map((binding) => binding.parameterIdRaw),
      durationMs: candidate.state.timing.durationMs,
      playbackClockAvailable: true,
    });
    return true;
  }

  /** Begin a parameter-weight release without resetting presentation state. */
  public releaseActiveMotion(): boolean {
    const releasedPlan = this.releaseDirectParameterPlan();
    if (this._activeMotionResourceHandle === InvalidMotionQueueEntryHandleValue) return releasedPlan;
    this._motionManager.releaseCurrentMotion();
    return true;
  }

  private releaseDirectParameterPlan(): boolean {
    const state = this._directParameterPlanState;
    if (!state) return false;
    if (state.releaseStartedAtMs === null) {
      const clockMs = state.playbackClockReader.getElapsedMs();
      state.releaseStartedAtMs = Math.max(
        state.presentationElapsedMs,
        clockMs !== null && Number.isFinite(clockMs) ? clockMs : 0,
      );
    }
    return true;
  }

  public stopDirectParameterPlan(
    reason = "",
    status: DirectParameterPlanTerminalStatus = "stopped",
  ): void {
    const state = this._directParameterPlanState;
    this._directParameterPlanState = null;
    const normalizedReason = reason ? String(reason) : "";
    this._directParameterPlanError =
      state && (status === "failed" || status === "rejected")
        ? normalizedReason
        : "";
    if (state && normalizedReason) {
      const message = `[APP] Direct parameter plan ${status}: ${normalizedReason}`;
      if (status === "failed" || status === "rejected") {
        console.error(message);
      } else {
        console.info(message);
      }
    }
    if (state) {
      this.emitDirectParameterPlanTerminal(state, reason, status, true);
    }
  }

  public getDirectParameterPlanError(): string {
    return this._directParameterPlanError || "";
  }

  public hasActiveDirectParameterPlan(): boolean {
    return this._directParameterPlanState !== null;
  }

  private buildDirectParameterPlanState(
    parsed: DirectParameterExecutionPlan,
    runId: string,
    onTerminal: DirectParameterPlanState["onTerminal"],
    playbackClockReader: { getElapsedMs: () => number | null },
  ): DirectParameterPlanCandidate {
    const normalizedRunId = runId
      || `direct-plan-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const semanticBindings: DirectSemanticParameterBinding[] = [];
    const seenParameterIndices = new Set<number>();

    for (const [index, item] of parsed.plan.parameters.entries()) {
      const parameterIdRaw = String(item.parameter_id || "").trim();
      const axisId = String(item.axis_id || "").trim();
      const parameterIndex = this.resolveWritableParameterIndex(parameterIdRaw);
      if (parameterIndex === null) {
        return {
          ok: false,
          reason: `parameter_plan_missing_runtime_parameter:${axisId}:${parameterIdRaw || index}`,
        };
      }
      if (seenParameterIndices.has(parameterIndex)) {
        return {
          ok: false,
          reason: `parameter_plan_duplicate_runtime_parameter:${axisId}:${parameterIdRaw}`,
        };
      }
      const minValue = this._model.getParameterMinimumValue(parameterIndex);
      const maxValue = this._model.getParameterMaximumValue(parameterIndex);
      if (!Number.isFinite(minValue) || !Number.isFinite(maxValue) || minValue > maxValue) {
        return { ok: false, reason: `parameter_plan_invalid_runtime_range:${parameterIdRaw}` };
      }
      const targetValue = Number(item.target_value);
      if (targetValue < minValue || targetValue > maxValue) {
        return { ok: false, reason: `parameter_plan_target_out_of_runtime_range:${parameterIdRaw}` };
      }
      const neutralTargetValue = Number(item.neutral_target_value);
      if (neutralTargetValue < minValue || neutralTargetValue > maxValue) {
        return { ok: false, reason: `parameter_plan_neutral_out_of_runtime_range:${parameterIdRaw}` };
      }
      const keyframes = Array.isArray(item.keyframes)
        ? item.keyframes.map((keyframe) => ({
            atMs: Number(keyframe.at_ms),
            transitionMs: Number(keyframe.transition_ms),
            value: Number(keyframe.target_value),
          }))
        : [];
      const initialValue = this._model.getParameterValueByIndex(parameterIndex);
      if (keyframes.length >= 2 && keyframes[0].atMs === keyframes[1].atMs) {
        keyframes[0].value = initialValue;
      }
      if (keyframes.some((keyframe) => keyframe.value < minValue || keyframe.value > maxValue)) {
        return { ok: false, reason: `parameter_plan_keyframe_out_of_runtime_range:${parameterIdRaw}` };
      }
      seenParameterIndices.add(parameterIndex);
      semanticBindings.push({
        axisId,
        parameterIdRaw,
        activationAtMs: Number(item.activation_at_ms),
        targetValue,
        neutralTargetValue,
        weight: Number(item.weight),
        keyframes,
        modulationAmplitude: 0,
        modulationDirection: 1,
        modulationDelayMs: 0,
        modulationPoints: [],
        modulation: item.modulation && typeof item.modulation === "object"
          ? {
            kind: String(item.modulation.kind || "").trim(),
            preset: String(item.modulation.preset || "").trim(),
            amplitude: Number.isFinite(item.modulation.amplitude)
              ? Number(item.modulation.amplitude)
              : null,
            direction: item.modulation.direction === -1 ? -1 : 1,
            delayMs: Number.isFinite(item.modulation.delay_ms)
              ? Number(item.modulation.delay_ms)
              : null,
            points: Array.isArray(item.modulation.points)
              ? item.modulation.points.map((point) => ({
                atMs: Number(point.at_ms),
                transitionMs: Number(point.transition_ms),
                value: Number(point.value),
              }))
              : [],
          }
          : null,
        maxSpeechOffset: Number(item.dynamics.max_speech_offset),
        parameterIndex,
        presentation: {
          parameterId: parameterIdRaw,
          initialValue,
          neutralValue: neutralTargetValue,
          maxVelocity: Number(item.dynamics.max_velocity),
          maxAcceleration: Number(item.dynamics.max_acceleration),
          response: item.dynamics.response,
          drivenOffset: null,
          velocity: 0,
          lastElapsedMs: null,
        },
      });
    }

    if (semanticBindings.length === 0) {
      return { ok: false, reason: "parameter_plan_parameters_empty_after_runtime_filter" };
    }

    for (const item of semanticBindings) {
      if (item.modulation) {
        const modulation = this.resolveSpeechPoseModulation(item);
        item.modulationAmplitude = modulation.amplitude;
        item.modulationDirection = modulation.direction;
        item.modulationDelayMs = modulation.delayMs;
        item.modulationPoints = modulation.points;
      }
    }

    const expressionId = parsed.plan.resource?.kind === "expression"
      ? String(parsed.plan.resource.expression_id || "").trim()
      : "";
    if (expressionId && this._expressions.getValue(expressionId) == null) {
      return { ok: false, reason: `expression_not_found:${expressionId}` };
    }

    console.info("[LAppModel] Semantic parameter bindings ready. Activating parameter plan.", {
      parameterCount: semanticBindings.length,
      profileId: parsed.plan.profile_id,
      profileRevision: parsed.plan.profile_revision,
    });
    return {
      ok: true,
      state: {
      sourceId: normalizedRunId,
      mode: parsed.plan.mode,
      emotionLabel: parsed.plan.emotion_label,
      timing: parsed.timing,
      semanticBindings,
      playbackClockReader,
      presentationElapsedMs: 0,
      observedValues: new Map(),
      presentation: { firstGuidedChangeMs: null, lastGuidedChangeMs: null, firstSpeechPostureMs: null },
      diagnosticFrameCount: 0,
      releaseStartedAtMs: null,
      runId: normalizedRunId,
      onTerminal: onTerminal,
      expressionId: expressionId || null,
      terminalEmitted: false,
      },
    };
  }

  private emitDirectParameterPlanTerminal(
    state: DirectParameterPlanState,
    reason: string,
    status: "completed" | "stopped" | "failed" | "rejected",
    stopOwnedExpression: boolean,
  ): void {
    if (state.terminalEmitted) {
      return;
    }
    state.terminalEmitted = true;
    let expressionStopError: unknown = null;
    if (stopOwnedExpression && state.expressionId) {
      try {
        this.stopExpression();
      } catch (error) {
        console.error("[LAppModel] direct plan expression stop failed.", error);
        expressionStopError = error;
      }
    }
    try {
      state.onTerminal?.({
        runId: state.runId,
        presentation: state.presentation,
        status,
        reason: reason || undefined,
      });
    } catch (error) {
      console.error("[LAppModel] direct plan terminal observer failed.", error);
    }
    if (expressionStopError !== null) {
      throw expressionStopError;
    }
  }

  public beginExternalAudioSignalSource(
    sourceId: string,
    options?: ExternalAudioSignalSourceOptions,
  ): void {
    const bindings = this.createInteractionBindings({
      axisId: "speech", bindings: options?.postureBindings ?? [],
    });
    this._activeParameterRuntime.beginExternalAudioSignalSource(sourceId, options, bindings);
  }

  public endExternalAudioSignalSource(sourceId: string): void {
    this._activeParameterRuntime.endExternalAudioSignalSource(sourceId);
  }

  public hasConfiguredLipSyncParameters(): boolean {
    return this._activeParameterRuntime.hasConfiguredLipSyncParameters(
      this._model,
      this._lipSyncIds,
    );
  }

  public startInteractionSway(input: InteractionSwayInput): boolean {
    if (!this._model || this._state != LoadStep.CompleteSetup) {
      return false;
    }
    const bindings = this.createInteractionBindings(input);
    if (!bindings.length || ![input.delayMs, input.attackMs, input.holdMs]
      .every((ms) => Number.isFinite(ms) && ms >= 0)) {
      return false;
    }
    // Use the pose that was visible when the turn began. Keep a pronounced
    // pose undisturbed; for a small lean, continue in its semantic direction.
    let lean = 0;
    for (const binding of bindings) {
      if (binding.weight === 0) continue;
      const offset = binding.presentation.initialValue - binding.neutralValue;
      const positive = binding.positiveValue - binding.neutralValue;
      const negative = binding.negativeValue - binding.neutralValue;
      const ratio = offset * positive > 0 ? offset / positive
        : offset * negative > 0 ? -offset / negative : 0;
      if (Math.abs(ratio) > Math.abs(lean)) lean = ratio;
    }
    const excursion = 0.35;
    if (Math.abs(lean) >= excursion) return false;
    this._activeParameterRuntime.startInteractionSway({
      startedAtMs: performance.now(),
      delayMs: input.delayMs,
      attackMs: input.attackMs,
      holdMs: input.holdMs,
      targetRatio: lean < 0 ? -excursion : excursion,
      elapsedMs: 0,
      bindings,
    });
    return true;
  }

  public stopInteractionSway(): void {
    this._activeParameterRuntime.stopInteractionSway();
  }

  public startInteractionGaze(input: InteractionGazeInput): boolean {
    if (!this._model || this._state != LoadStep.CompleteSetup
        || !Number.isFinite(input.target.horizontalRatio) || !Number.isFinite(input.target.verticalRatio)) {
      return false;
    }
    const bindings = this.createInteractionBindings(input);
    if (!bindings.length) {
      return false;
    }
    const feedback = input.horizontalHeadFeedback;
    const index = feedback && Number.isFinite(feedback.neutral) && Number.isFinite(feedback.eyeUnitsPerHeadUnit)
      ? this.resolveWritableParameterIndex(feedback.parameterId) : null;
    this._activeParameterRuntime.startInteractionGaze({
      horizontalHeadFeedback: index !== null && feedback
        ? { index, neutral: feedback.neutral, eyeUnitsPerHeadUnit: feedback.eyeUnitsPerHeadUnit, eyeOffset: 0 } : undefined,
      target: input.target,
      startedAtMs: performance.now(),
      elapsedMs: 0,
      bindings,
      timing: this.createPersistentInteractionTiming(),
    });
    return true;
  }

  public updateInteractionGaze(target: GazeTarget): boolean {
    return this._activeParameterRuntime.updateInteractionGaze(target);
  }

  public stopInteractionGaze(): void {
    this._activeParameterRuntime.stopInteractionGaze();
  }

  private createInteractionBindings(
    input: Pick<InteractionSwayInput, "axisId" | "bindings">,
  ): ActiveInteractionSwayState["bindings"] {
    if (!this._model) {
      return [];
    }
    const bindings: ActiveInteractionSwayState["bindings"] = [];
    const seenParameterIndices = new Set<number>();
    for (const binding of input.bindings) {
      const axisId = binding.axisId?.trim() || input.axisId;
      const targetRatioScale = Number.isFinite(binding.targetRatioScale)
        ? Math.max(0, Math.min(1, binding.targetRatioScale as number))
        : 1;
      const parameterIdRaw = binding.parameterId.trim();
      const parameterIndex = this.resolveWritableParameterIndex(parameterIdRaw);
      if (parameterIndex === null || seenParameterIndices.has(parameterIndex)) {
        return [];
      }
      const negativeValue = binding.neutralValue
        + (binding.negativeValue - binding.neutralValue) * targetRatioScale;
      const positiveValue = binding.neutralValue
        + (binding.positiveValue - binding.neutralValue) * targetRatioScale;
      const minValue = this._model.getParameterMinimumValue(parameterIndex);
      const maxValue = this._model.getParameterMaximumValue(parameterIndex);
      if (
        !Number.isFinite(minValue)
        || !Number.isFinite(maxValue)
        || minValue > maxValue
        || ![binding.neutralValue, negativeValue, positiveValue].every(
          (value) => Number.isFinite(value) && value >= minValue && value <= maxValue,
        )
      ) {
        return [];
      }
      seenParameterIndices.add(parameterIndex);
      bindings.push({
        targetComponent: binding.targetComponent,
        onsetDelayMs: binding.onsetDelayMs,
        axisId,
        parameterIdRaw,
        parameterIndex,
        neutralValue: binding.neutralValue,
        negativeValue,
        positiveValue,
        weight: binding.weight,
        presentation: {
          parameterId: parameterIdRaw,
          initialValue: this._model.getParameterValueByIndex(parameterIndex),
          neutralValue: binding.neutralValue,
          maxVelocity: binding.maxVelocity,
          maxAcceleration: binding.maxAcceleration,
          response: binding.response,
          drivenOffset: null,
          velocity: 0,
          lastElapsedMs: null,
        },
      });
    }
    return bindings;
  }

  private createPersistentInteractionTiming(): ActiveInteractionGazeState["timing"] {
    return {
      durationMs: Number.MAX_SAFE_INTEGER,
      blendInMs: 0,
      holdMs: Number.MAX_SAFE_INTEGER,
      blendOutMs: 0,
      totalMs: Number.MAX_SAFE_INTEGER,
    };
  }

  private resolveSpeechPoseModulation(
    item: DirectSemanticParameterBinding,
  ): {
    amplitude: number;
    direction: number;
    delayMs: number;
    points: DirectSemanticParameterBinding["modulationPoints"];
  } {
    const modulation = this.parseSpeechPoseModulation(item);
    const amplitude = Math.min(
      item.maxSpeechOffset,
      Math.max(0, modulation.amplitude ?? 0),
    );
    return {
      amplitude,
      direction: modulation.direction ?? 1,
      delayMs: modulation.delayMs ?? 0,
      points: modulation.points,
    };
  }

  private parseSpeechPoseModulation(item: DirectSemanticParameterBinding): {
    amplitude: number | null;
    direction: number | null;
    delayMs: number | null;
    points: DirectSemanticParameterBinding["modulationPoints"];
  } {
    const modulation = item.modulation;
    if (!modulation || modulation.kind !== "speech_gesture_track") {
      return {
        amplitude: null,
        direction: null,
        delayMs: null,
        points: [],
      };
    }

    return {
      amplitude: modulation.amplitude,
      direction: modulation.direction === -1 ? -1 : 1,
      delayMs: modulation.delayMs,
      points: modulation.points,
    };
  }

  private eyesOwned(ids: ReadonlySet<string>): boolean {
    if (this._directParameterPlanState?.semanticBindings.some(binding => ids.has(binding.parameterIdRaw))
      || this._activeParameterRuntime.ownsEyeParameters(ids)) return true;

    for (const manager of [this._motionManager, this._expressionManager]) {
      const entries = manager?.getCubismMotionQueueEntries();
      for (let i = 0; entries && i < entries.getSize(); i++) {
        const entry = entries.at(i);
        if (!entry?.isAvailable() || entry.isFinished()) continue;
        const motion = entry.getCubismMotion();
        if (!motion) continue;
        let parameters = this.resourceParameters.get(motion);
        if (!parameters) {
          parameters = new Set<string>();
          if (motion instanceof CubismMotion) {
            const curves = motion._motionData.curves;
            for (let j = 0; j < curves.getSize(); j++) {
              const curve = curves.at(j);
              const id = curve.id.getString().s;
              if (curve.type === CubismMotionCurveTarget.CubismMotionCurveTarget_Parameter) parameters.add(id);
              if (curve.type === CubismMotionCurveTarget.CubismMotionCurveTarget_Model && id === "EyeBlink") {
                for (const lid of this.blinkParameters) parameters.add(lid);
              }
            }
          } else if (motion instanceof CubismExpressionMotion) {
            const values = motion.getExpressionParameters();
            for (let j = 0; j < values.getSize(); j++) parameters.add(values.at(j).parameterId.getString().s);
          }
          this.resourceParameters.set(motion, parameters);
        }
        for (const id of ids) if (parameters.has(id)) return true;
      }
    }
    return false;
  }

  private isParameterIndexWritable(parameterIndex: number): boolean {
    if (!this._model) {
      return false;
    }
    return parameterIndex >= 0 && parameterIndex < this._model.getParameterCount();
  }

  private appendNormalizedParameterContribution(
    contributions: ParameterContribution[],
    parameterId: CubismIdHandle,
    normalizedValue: number,
    owner: "drag" | "speech_gaze",
    source: string,
    priority: number,
  ): void {
    if (!this._model || !Number.isFinite(normalizedValue)) {
      return;
    }
    const parameterIndex = this._model.getParameterIndex(parameterId);
    if (!this.isParameterIndexWritable(parameterIndex)) {
      return;
    }
    const clamped = Math.max(-1, Math.min(1, normalizedValue));
    const minimum = this._model.getParameterMinimumValue(parameterIndex);
    const defaultValue = this._model.getParameterDefaultValue(parameterIndex);
    const maximum = this._model.getParameterMaximumValue(parameterIndex);
    const delta = clamped >= 0
      ? (maximum - defaultValue) * clamped
      : (defaultValue - minimum) * clamped;
    if (Math.abs(delta) < 0.000001) return;
    contributions.push({
      parameterIdRaw: parameterId.getString().s,
      parameterIndex,
      owner,
      source,
      value: delta,
      weight: 1,
      priority,
      operation: "offset",
    });
  }

  private resolveWritableParameterIndex(parameterName: string): number | null {
    if (!this._model) {
      console.warn(`[LAppModel] resolveWritableParameterIndex('${parameterName}'): no model`);
      return null;
    }
    const normalizedName = String(parameterName || "").trim();
    if (!normalizedName) {
      console.warn(`[LAppModel] resolveWritableParameterIndex('${parameterName}'): empty name`);
      return null;
    }
    const idManager = CubismFramework.getIdManager();
    if (idManager) {
      const parameterId = idManager.getId(normalizedName);
      if (parameterId) {
        const parameterIndex = this._model.getParameterIndex(parameterId);
        if (this.isParameterIndexWritable(parameterIndex)) {
          if (LAppDefine.DebugLogEnable) {
            console.info(`[LAppModel] resolveWritableParameterIndex: resolved '${normalizedName}' via idManager -> index=${parameterIndex}`);
          }
          return parameterIndex;
        }
        console.error(`[LAppModel] resolveWritableParameterIndex('${parameterName}'): parameter is not writable (index=${parameterIndex}, model paramCount=${this._model.getParameterCount()}).`);
      }
    } else {
      console.error(`[LAppModel] resolveWritableParameterIndex('${parameterName}'): Cubism id manager is unavailable.`);
    }
    console.error(`[LAppModel] resolveWritableParameterIndex('${parameterName}'): exact parameter binding was not found.`);
    return null;
  }

  /**
   * コンストラクタ
   */
  public constructor() {
    super();


    this._modelSetting = null;
    this._modelHomeDir = null;
    this._userTimeSeconds = 0.0;
    this._tapExpressionExpiresAtSeconds = null;

    this._eyeBlinkIds = new csmVector<CubismIdHandle>();
    this._lipSyncIds = new csmVector<CubismIdHandle>();

    this._motions = new csmMap<string, ACubismMotion>();
    this._expressions = new csmMap<string, ACubismMotion>();

    this._hitArea = new csmVector<csmRect>();
    this._userArea = new csmVector<csmRect>();

    const idManager = CubismFramework.getIdManager();
    
    if (idManager) {
      this._idParamAngleX = idManager.getId(
        CubismDefaultParameterId.ParamAngleX
      );
      this._idParamAngleY = idManager.getId(
        CubismDefaultParameterId.ParamAngleY
      );
      this._idParamAngleZ = idManager.getId(
        CubismDefaultParameterId.ParamAngleZ
      );
      this._idParamEyeBallX = idManager.getId(
        CubismDefaultParameterId.ParamEyeBallX
      );
      this._idParamEyeBallY = idManager.getId(
        CubismDefaultParameterId.ParamEyeBallY
      );
      this._idParamBodyAngleX = idManager.getId(
        CubismDefaultParameterId.ParamBodyAngleX
      );
    } else {
      // Initialize handles with null to avoid undefined errors
      this._idParamAngleX = null;
      this._idParamAngleY = null;
      this._idParamAngleZ = null;
      this._idParamEyeBallX = null;
      this._idParamEyeBallY = null;
      this._idParamBodyAngleX = null;
    }

    if (LAppDefine.MOCConsistencyValidationEnable) {
      this._mocConsistency = true;
    }

    this._state = LoadStep.LoadAssets;
    this._expressionCount = 0;
    this._textureCount = 0;
    this._motionCount = 0;
    this._allMotionCount = 0;
    this._consistency = false;
    this._directParameterPlanState = null;
    this._directParameterPlanError = "";
    this._bodyMotionTrackError = "";
    this._motionStartError = "";
    this._activeParameterRuntime = new ActiveParameterRuntime();
    this._physicsResponseScale = 1;
    this._physicsResponseProtectedParameterIds = new Set<string>();
    this._physicsInputParameterIds = new Set<string>();
    this._physicsOutputParameterIds = new Set<string>();
    this._physicsResponseParameterIndices = [];
    this._physicsResponseBaselineValues = new Float32Array(0);
  }

  _modelSetting: ICubismModelSetting; // モデルセッティング情報
  _modelHomeDir: string; // モデルセッティングが置かれたディレクトリ
  _userTimeSeconds: number; // デルタ時間の積算値[秒]

  _eyeBlinkIds: csmVector<CubismIdHandle>; // モデルに設定された瞬き機能用パラメータID
  _lipSyncIds: csmVector<CubismIdHandle>; // モデルに設定されたリップシンク機能用パラメータID

  _motions: csmMap<string, ACubismMotion>; // 読み込まれているモーションのリスト
  _expressions: csmMap<string, ACubismMotion>; // 読み込まれている表情のリスト
  private _expressionStartError = '';
  private _tapExpressionExpiresAtSeconds: number | null;

  _hitArea: csmVector<csmRect>;
  _userArea: csmVector<csmRect>;

  _idParamAngleX: CubismIdHandle; // パラメータID: ParamAngleX
  _idParamAngleY: CubismIdHandle; // パラメータID: ParamAngleY
  _idParamAngleZ: CubismIdHandle; // パラメータID: ParamAngleZ
  _idParamEyeBallX: CubismIdHandle; // パラメータID: ParamEyeBallX
  _idParamEyeBallY: CubismIdHandle; // パラメータID: ParamEyeBAllY
  _idParamBodyAngleX: CubismIdHandle; // パラメータID: ParamBodyAngleX

  _state: LoadStep; // 現在のステータス管理用
  _expressionCount: number; // 表情データカウント
  _textureCount: number; // テクスチャカウント
  _motionCount: number; // モーションデータカウント
  _allMotionCount: number; // モーション総数
  _consistency: boolean; // MOC3一貫性チェック管理用
  _directParameterPlanState: DirectParameterPlanState | null;
  _directParameterPlanError: string;
  _bodyMotionTrackError: string;
  _motionStartError: string;
  private _activeParameterRuntime: ActiveParameterRuntime;
  private _physicsResponseScale: number;
  private _physicsResponseProtectedParameterIds: Set<string>;
  private _physicsInputParameterIds: Set<string>;
  private _physicsOutputParameterIds: Set<string>;
  private _physicsResponseParameterIndices: number[];
  private _physicsResponseBaselineValues: Float32Array;
}
