/**
 * Copyright(c) Live2D Inc. All rights reserved.
 *
 * Use of this source code is governed by the Live2D Open Software license
 * that can be found at https://www.live2d.com/eula/live2d-open-software-license-agreement_en.html.
 */

import { CubismFramework, Option } from '@framework/live2dcubismframework';

import * as LAppDefine from './lappdefine';
import { LAppLive2DManager } from './lapplive2dmanager';
import { LAppPal } from './lapppal';
import { LAppTextureManager } from './lapptexturemanager';
import { LAppView } from './lappview';
import { canvas, gl } from './lappglmanager';
import { live2dFrameMetrics } from './framemetrics';

const LIVE2D_FRAME_RENDERED_EVENT = new Event('ag99live:live2d-frame-rendered');
const BACKGROUND_FRAME_RATE_CHANGED_EVENT = 'ag99live:background-frame-rate-changed';

export let s_instance: LAppDelegate | null = null;
export let frameBuffer: WebGLFramebuffer | null = null;



/**
 * アプリケーションクラス。
 * Cubism SDKの管理を行う。
 * 
 * 应用程序类。
 * 管理Cubism SDK。
 * 
 */
export class LAppDelegate {
  /**
   * クラスのインスタンス（シングルトン）を返す。
   * インスタンスが生成されていない場合は内部でインスタンスを生成する。
   * 
   * 返回类的实例（单例）。
   * 如果尚未创建实例，则在内部创建实例。
   *
   * @return クラスのインスタンス
   */
  public static getInstance(): LAppDelegate {
    if (s_instance == null) {
      s_instance = new LAppDelegate();
    }

    return s_instance;
  }

  /**
   * クラスのインスタンス（シングルトン）を解放する。
   * 
   * 释放类的实例（单例）。
   * 
   */
  public static releaseInstance(): void {
    const instance = s_instance;
    s_instance = null;
    instance?.release();
  }

  /**
   * Initialize the application.
   */
  public initialize(): boolean {
    if (!canvas || !gl) {
      console.error('Live2D initialize failed: canvas or webgl context is unavailable.');
      return false;
    }

    if (LAppDefine.CanvasSize === 'auto') {
      this._resizeCanvas();
    } else {
      canvas.width = LAppDefine.CanvasSize.width;
      canvas.height = LAppDefine.CanvasSize.height;
    }

    if (!frameBuffer) {
      frameBuffer = gl.getParameter(gl.FRAMEBUFFER_BINDING);
    }

    // 透過設定
    // 透明设置
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    gl.clearDepth(1.0);

    const supportTouch: boolean = 'ontouchend' in canvas;
    this._boundCanvas = canvas;
    this._useTouchEvents = supportTouch;

    if (supportTouch) {
      // タッチ関連コールバック関数登録
      // 注册触摸相关回调函数
      canvas.addEventListener('touchstart', onTouchBegan, { passive: true });
      canvas.addEventListener('touchmove', onTouchMoved, { passive: true });
      canvas.addEventListener('touchend', onTouchEnded, { passive: true });
      canvas.addEventListener('touchcancel', onTouchCancel, { passive: true });
    } else {
      // マウス関連コールバック関数登録
      // 注册鼠标相关回调函数
      canvas.addEventListener('mousedown', onClickBegan, { passive: true });
      canvas.addEventListener('mousemove', onMouseMoved, { passive: true });
      canvas.addEventListener('mouseup', onClickEnded, { passive: true });
    }

    // AppViewの初期化
    this._view!.initialize();

    // Cubism SDKの初期化
    this.initializeCubism();

    return true;
  }

  /**
   * Resize canvas and re-initialize view.
   */
  public onResize(): void {
    this._resizeCanvas();

    if (!this._view || !canvas) {
      return;
    }

    const width = canvas.width;
    const height = canvas.height;
    if (width === this._lastResizeWidth && height === this._lastResizeHeight) {
      return;
    }

    this._lastResizeWidth = width;
    this._lastResizeHeight = height;
    this._view.initialize();
    this._view.initializeShader();
  }

  /**
   * 解放する。
   */
  public release(): void {
    const releaseErrors: unknown[] = [];
    const releaseStep = (step: string, action: () => void): void => {
      try {
        action();
      } catch (error) {
        console.error(`[LAppDelegate] ${step} failed during release.`, error);
        releaseErrors.push(error);
      }
    };
    this._isRunning = false;
    if (this._rafId !== null) {
      cancelAnimationFrame(this._rafId);
      this._rafId = null;
    }

    if (this._backgroundFrameRateChangeListener) {
      window.removeEventListener(
        BACKGROUND_FRAME_RATE_CHANGED_EVENT,
        this._backgroundFrameRateChangeListener,
      );
      this._backgroundFrameRateChangeListener = null;
    }

    if (this._boundCanvas) {
      if (this._useTouchEvents) {
        this._boundCanvas.removeEventListener('touchstart', onTouchBegan);
        this._boundCanvas.removeEventListener('touchmove', onTouchMoved);
        this._boundCanvas.removeEventListener('touchend', onTouchEnded);
        this._boundCanvas.removeEventListener('touchcancel', onTouchCancel);
      } else {
        this._boundCanvas.removeEventListener('mousedown', onClickBegan);
        this._boundCanvas.removeEventListener('mousemove', onMouseMoved);
        this._boundCanvas.removeEventListener('mouseup', onClickEnded);
      }
      this._boundCanvas = null;
    }

    const textureManager = this._textureManager;
    this._textureManager = null;
    releaseStep('texture manager release', () => textureManager?.release());

    const view = this._view;
    this._view = null;
    releaseStep('view release', () => view?.release());

    // リソースを解放
    releaseStep('model manager release', () => LAppLive2DManager.releaseInstance());

    // Cubism SDKの解放
    releaseStep('Cubism Framework dispose', () => CubismFramework.dispose());

    if (releaseErrors.length > 0) {
      throw releaseErrors[0];
    }
  }

  /**
   * 実行処理。
   * 执行处理。
   */
  public run(): void {
    if (this._isRunning) {
      return;
    }
    this._isRunning = true;
    const configuredBackgroundFrameRate = Number(
      document.documentElement.dataset.live2dBackgroundFrameRate,
    );
    if (Number.isFinite(configuredBackgroundFrameRate) && configuredBackgroundFrameRate > 0) {
      LAppDefine.setBackgroundFrameRate(configuredBackgroundFrameRate);
    }
    this._backgroundFrameRateChangeListener = (event: Event): void => {
      const nextFrameRate = (event as CustomEvent<unknown>).detail;
      if (typeof nextFrameRate === 'number') {
        LAppDefine.setBackgroundFrameRate(nextFrameRate);
      }
    };
    window.addEventListener(
      BACKGROUND_FRAME_RATE_CHANGED_EVENT,
      this._backgroundFrameRateChangeListener,
    );
    let nextFrameDeadlineMs = performance.now();
    let scheduledFrameRate = 0;

    // メインループ
    // 主循环
    const loop = (): void => {
      // インスタンスの有無の確認
      // 检查实例是否存在
      if (s_instance == null) {
        this._isRunning = false;
        this._rafId = null;
        return;
      }

      // 時間更新
      if (LAppDefine.ENABLE_LIMITED_FRAME_RATE) {
        const isBackgroundTab =
          typeof document !== "undefined" ? document.hidden : false;
        const targetFrameRate = isBackgroundTab
          ? Math.max(
            1,
            Math.min(LAppDefine.BACKGROUND_FRAME_RATE, LAppDefine.LIMITED_FRAME_RATE),
          )
          : LAppDefine.LIMITED_FRAME_RATE;

        const frameIntervalMs = 1000 / targetFrameRate;
        if (scheduledFrameRate !== targetFrameRate) {
          scheduledFrameRate = targetFrameRate;
          nextFrameDeadlineMs = performance.now();
        }
        const nowMs = performance.now();
        // RAF may arrive a fraction of a millisecond before the deadline.
        // Use a small tolerance and an accumulated deadline so high-refresh
        // displays do not lose an entire frame because of timer quantization.
        if (nowMs + 0.5 < nextFrameDeadlineMs) {
          this._rafId = requestAnimationFrame(loop);
          return;
        }
        if (nowMs - nextFrameDeadlineMs > frameIntervalMs * 2) {
          nextFrameDeadlineMs = nowMs + frameIntervalMs;
        } else {
          nextFrameDeadlineMs += frameIntervalMs;
        }
      }

      LAppPal.updateTime(true);
      live2dFrameMetrics.beginFrame();


      // 画面の初期化
      // 屏幕初始化
      gl!.clearColor(0.0, 0.0, 0.0, 0.0);

      // カラーバッファや深度バッファをクリアする
      // 清除颜色缓冲区和深度缓冲区
      gl!.clear(gl!.COLOR_BUFFER_BIT | gl!.DEPTH_BUFFER_BIT);

      // 描画更新
      // CubismRenderer_WebGL.preDraw owns the draw-state setup for each model
      // pass. Avoid reapplying depth and blend state before every frame.
      const renderStartedAt = performance.now();
      this._view!.render();
      live2dFrameMetrics.record("webgl_render", performance.now() - renderStartedAt);
      window.dispatchEvent(LIVE2D_FRAME_RENDERED_EVENT);
      live2dFrameMetrics.endFrame();

      // ループのために再帰呼び出し
      // 递归调用以进行循环
      this._rafId = requestAnimationFrame(loop);
    };
    loop();
  }

  /**
   * シェーダーを登録する。
   * 注册着色器。
   */
  public createShader(): WebGLProgram | null {
    // バーテックスシェーダーのコンパイル
    // 编译顶点着色器
    const vertexShaderId = gl!.createShader(gl!.VERTEX_SHADER);

    if (vertexShaderId == null) {
      LAppPal.printMessage('failed to create vertexShader');
      return null;
    }

    const vertexShader: string =
      'precision mediump float;' +
      'attribute vec3 position;' +
      'attribute vec2 uv;' +
      'varying vec2 vuv;' +
      'void main(void)' +
      '{' +
      '   gl_Position = vec4(position, 1.0);' +
      '   vuv = uv;' +
      '}';

    gl!.shaderSource(vertexShaderId, vertexShader);
    gl!.compileShader(vertexShaderId);

    // フラグメントシェーダのコンパイル
    const fragmentShaderId = gl!.createShader(gl!.FRAGMENT_SHADER);

    if (fragmentShaderId == null) {
      LAppPal.printMessage('failed to create fragmentShader');
      return null;
    }

    const fragmentShader: string =
      'precision mediump float;' +
      'varying vec2 vuv;' +
      'uniform sampler2D texture;' +
      'void main(void)' +
      '{' +
      '   gl_FragColor = texture2D(texture, vuv);' +
      '}';

    gl!.shaderSource(fragmentShaderId, fragmentShader);
    gl!.compileShader(fragmentShaderId);

    // プログラムオブジェクトの作成
    // 创建程序对象
    const programId = gl!.createProgram();
    gl!.attachShader(programId!, vertexShaderId);
    gl!.attachShader(programId!, fragmentShaderId);

    gl!.deleteShader(vertexShaderId);
    gl!.deleteShader(fragmentShaderId);

    // リンク
    // 链接
    gl!.linkProgram(programId!);

    gl!.useProgram(programId);

    return programId;
  }

  /**
   * View情報を取得する。
   */
  public getView(): LAppView | null {
    return this._view;
  }

  public getTextureManager(): LAppTextureManager | null {
    return this._textureManager;
  }

  /**
   * コンストラクタ
   * 构造函数
   */
  constructor() {
    this._captured = false;
    this._mouseX = 0.0;
    this._mouseY = 0.0;
    this._isEnd = false;
    this._isRunning = false;
    this._rafId = null;
    this._boundCanvas = null;
    this._useTouchEvents = false;
    this._lastResizeWidth = 0;
    this._lastResizeHeight = 0;
    this._backgroundFrameRateChangeListener = null;

    this._cubismOption = new Option();
    this._view = new LAppView();
    this._textureManager = new LAppTextureManager();
  }

  /**
   * Cubism SDKの初期化
   */
  public initializeCubism(): void {
    // setup cubism
    this._cubismOption.logFunction = LAppPal.printMessage;
    this._cubismOption.loggingLevel = LAppDefine.CubismLoggingLevel;
    CubismFramework.startUp(this._cubismOption);

    // initialize cubism
    CubismFramework.initialize();

    // load model
    LAppLive2DManager.getInstance();

    LAppPal.updateTime();

    this._view!.initializeShader();
  }

  /**
   * Resize the canvas to fill the screen.
   */
  private _resizeCanvas(): void {
    if (!canvas || !gl) {
      console.warn("Canvas is null, skipping resize");
      return;
    }
    const dpr = LAppDefine.getRenderDevicePixelRatio();
    const targetWidth = Math.max(1, Math.round(canvas.clientWidth * dpr));
    const targetHeight = Math.max(1, Math.round(canvas.clientHeight * dpr));

    canvas.width = targetWidth;
    canvas.height = targetHeight;
    gl.viewport(0, 0, gl.drawingBufferWidth, gl.drawingBufferHeight);
  }

  _cubismOption: Option; // Cubism SDK Option
  _view: LAppView | null; // View情報  // 视图信息
  _captured: boolean; // クリックしているか // 是否点击
  _mouseX: number; // マウスX座標 // 鼠标X坐标
  _mouseY: number; // マウスY座標 // 鼠标Y坐标
  _isEnd: boolean; // APP終了しているか // APP是否已结束
  _isRunning: boolean; // 主循环是否在运行
  _rafId: number | null; // requestAnimationFrame id
  _boundCanvas: HTMLCanvasElement | null; // 当前绑定监听器的 canvas
  _useTouchEvents: boolean; // 当前是否使用 touch 事件绑定
  _lastResizeWidth: number; // last canvas width handled by onResize
  _lastResizeHeight: number; // last canvas height handled by onResize
  _backgroundFrameRateChangeListener: ((event: Event) => void) | null;
  _textureManager: LAppTextureManager | null; // テクスチャマネージャー // 纹理管理器
}

/**
 * クリックしたときに呼ばれる。
 * 当单击时调用。
 */
function onClickBegan(e: MouseEvent): void {
  if ((window as Window & { __ag99PetWindowDragging?: boolean }).__ag99PetWindowDragging) {
    return;
  }
  if (!LAppDelegate.getInstance()._view) {
    LAppPal.printMessage('view notfound');
    return;
  }
  LAppDelegate.getInstance()._captured = true;

  const posX: number = e.pageX;
  const posY: number = e.pageY;

  LAppDelegate.getInstance()._view!.onTouchesBegan(posX, posY);
}

/**
 * マウスポインタが動いたら呼ばれる。
 */
function onMouseMoved(e: MouseEvent): void {
  if ((window as Window & { __ag99PetWindowDragging?: boolean }).__ag99PetWindowDragging) {
    return;
  }
  if (!LAppDelegate.getInstance()._captured) {
    return;
  }

  if (!LAppDelegate.getInstance()._view) {
    LAppPal.printMessage('view notfound');
    return;
  }

  const rect = (e.target as Element).getBoundingClientRect();
  const posX: number = e.clientX - rect.left;
  const posY: number = e.clientY - rect.top;

  LAppDelegate.getInstance()._view!.onTouchesMoved(posX, posY);
}

/**
 * クリックが終了したら呼ばれる。
 */
function onClickEnded(e: MouseEvent): void {
  if ((window as Window & { __ag99PetWindowDragging?: boolean }).__ag99PetWindowDragging
    || !LAppDelegate.getInstance()._captured) {
    LAppDelegate.getInstance()._captured = false;
    LAppDelegate.getInstance()._view?.onTouchesCancelled();
    return;
  }
  LAppDelegate.getInstance()._captured = false;
  if (!LAppDelegate.getInstance()._view) {
    LAppPal.printMessage('view notfound');
    return;
  }

  const rect = (e.target as Element).getBoundingClientRect();
  const posX: number = e.clientX - rect.left;
  const posY: number = e.clientY - rect.top;

  LAppDelegate.getInstance()._view!.onTouchesEnded(posX, posY);
}

/**
 * タッチしたときに呼ばれる。
 */
function onTouchBegan(e: TouchEvent): void {
  if ((window as Window & { __ag99PetWindowDragging?: boolean }).__ag99PetWindowDragging) {
    return;
  }
  if (!LAppDelegate.getInstance()._view) {
    LAppPal.printMessage('view notfound');
    return;
  }

  LAppDelegate.getInstance()._captured = true;

  const posX = e.changedTouches[0].pageX;
  const posY = e.changedTouches[0].pageY;

  LAppDelegate.getInstance()._view!.onTouchesBegan(posX, posY);
}

/**
 * スワイプすると呼ばれる。
 */
function onTouchMoved(e: TouchEvent): void {
  if ((window as Window & { __ag99PetWindowDragging?: boolean }).__ag99PetWindowDragging) {
    return;
  }
  if (!LAppDelegate.getInstance()._captured) {
    return;
  }

  if (!LAppDelegate.getInstance()._view) {
    LAppPal.printMessage('view notfound');
    return;
  }

  const rect = (e.target as Element).getBoundingClientRect();

  const posX = e.changedTouches[0].clientX - rect.left;
  const posY = e.changedTouches[0].clientY - rect.top;

  LAppDelegate.getInstance()._view!.onTouchesMoved(posX, posY);
}

/**
 * タッチが終了したら呼ばれる。
 */
function onTouchEnded(e: TouchEvent): void {
  if ((window as Window & { __ag99PetWindowDragging?: boolean }).__ag99PetWindowDragging
    || !LAppDelegate.getInstance()._captured) {
    LAppDelegate.getInstance()._captured = false;
    LAppDelegate.getInstance()._view?.onTouchesCancelled();
    return;
  }
  LAppDelegate.getInstance()._captured = false;

  if (!LAppDelegate.getInstance()._view) {
    LAppPal.printMessage('view notfound');
    return;
  }

  const rect = (e.target as Element).getBoundingClientRect();

  const posX = e.changedTouches[0].clientX - rect.left;
  const posY = e.changedTouches[0].clientY - rect.top;

  LAppDelegate.getInstance()._view!.onTouchesEnded(posX, posY);
}

/**
 * タッチがキャンセルされると呼ばれる。
 */
function onTouchCancel(): void {
  LAppDelegate.getInstance()._captured = false;

  if (!LAppDelegate.getInstance()._view) {
    LAppPal.printMessage('view notfound');
    return;
  }

  LAppDelegate.getInstance()._view!.onTouchesCancelled();
}
