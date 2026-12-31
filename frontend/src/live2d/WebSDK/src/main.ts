// @ts-nocheck
/* eslint-disable no-underscore-dangle */
/**
 * Copyright(c) Live2D Inc. All rights reserved.
 *
 * Use of this source code is governed by the Live2D Open Software license
 * that can be found at https://www.live2d.com/eula/live2d-open-software-license-agreement_en.html.
 */

import { LAppDelegate } from "./lappdelegate";
import * as LAppDefine from "./lappdefine";
import { LAppAdapter } from "./lappadapter";
import { LAppGlManager } from "./lappglmanager";
import { LAppLive2DManager } from "./lapplive2dmanager";
import {
  loadModelViewOffsetX,
  loadModelViewOffsetY,
  loadModelViewScale,
  MODEL_VIEW_OFFSET_X_KEY,
  MODEL_VIEW_OFFSET_Y_KEY,
  MODEL_VIEW_SCALE_KEY,
  saveModelViewOffsetX,
  saveModelViewOffsetY,
  saveModelViewScale,
} from "../../../app/petPreferences";
import {
  beginLive2DModelLoad,
  cancelCurrentLive2DModelLoad,
  markLive2DModelFailed,
  waitForLive2DModelLoad,
} from "./modelreadiness";

let isInitializingLive2D = false;
let currentInitializationPromise: Promise<void> | null = null;
let boundPointerTarget: HTMLElement | null = null;
let boundMouseMoveHandler: ((event: MouseEvent) => void) | null = null;
let boundPointerMoveHandler: ((event: PointerEvent) => void) | null = null;
let boundPointerDownHandler: ((event: PointerEvent) => void) | null = null;
let boundPointerUpHandler: ((event: PointerEvent) => void) | null = null;
let boundPointerCancelHandler: ((event: PointerEvent) => void) | null = null;
let boundLostPointerCaptureHandler: ((event: PointerEvent) => void) | null = null;
let boundWheelHandler: ((event: WheelEvent) => void) | null = null;
let boundScaleStorageHandler: ((event: StorageEvent) => void) | null = null;
let setIgnoreMouseEventsBridge: ((ignore: boolean) => void) | null = null;
let lastIgnoreMouseEventsValue: boolean | null = null;
let lastPointerHitTestAt = 0;
const POINTER_HIT_TEST_INTERVAL_MS = 33;
const MODEL_SCALE_SAVE_DEBOUNCE_MS = 120;
let pendingModelViewScale: number | null = null;
let modelViewScaleSaveTimer: number | null = null;
let modelPanPointerId: number | null = null;
let modelPanLastClientX = 0;
let modelPanLastClientY = 0;
let modelInteractionPointerId: number | null = null;
let modelInteractionHitArea: string | null = null;
let modelInteractionStartScreenX = 0;
let modelInteractionStartScreenY = 0;
let modelInteractionDragged = false;
const MODEL_INTERACTION_DRAG_THRESHOLD_PX = 6;
const MODEL_INTERACTION_DRAG_SCALE_PX = 180;

function flushModelViewScaleSave(): void {
  if (modelViewScaleSaveTimer !== null) {
    window.clearTimeout(modelViewScaleSaveTimer);
    modelViewScaleSaveTimer = null;
  }
  if (pendingModelViewScale === null) {
    return;
  }
  saveModelViewScale(pendingModelViewScale);
  pendingModelViewScale = null;
}

function scheduleModelViewScaleSave(scale: number): void {
  pendingModelViewScale = scale;
  if (modelViewScaleSaveTimer !== null) {
    window.clearTimeout(modelViewScaleSaveTimer);
  }
  modelViewScaleSaveTimer = window.setTimeout(() => {
    modelViewScaleSaveTimer = null;
    flushModelViewScaleSave();
  }, MODEL_SCALE_SAVE_DEBOUNCE_MS);
}

function getPointerModelCoordinates(event: MouseEvent): { x: number; y: number } | null {
  const view = LAppDelegate.getInstance().getView();
  const canvas = document.getElementById("canvas") as HTMLCanvasElement | null;

  if (!view || !canvas || canvas.clientWidth <= 0 || canvas.clientHeight <= 0) {
    return null;
  }

  const rect = canvas.getBoundingClientRect();
  const relativeX = event.clientX - rect.left;
  const relativeY = event.clientY - rect.top;

  if (
    relativeX < 0
    || relativeY < 0
    || relativeX > rect.width
    || relativeY > rect.height
  ) {
    return null;
  }

  const scale = canvas.width / canvas.clientWidth;
  const scaledX = relativeX * scale;
  const scaledY = relativeY * scale;

  return {
    x: view.transformViewX(scaledX),
    y: view.transformViewY(scaledY),
  };
}

function getPointerDeviceDelta(
  event: PointerEvent,
  previousClientX: number,
  previousClientY: number,
): { x: number; y: number } | null {
  const canvas = document.getElementById("canvas") as HTMLCanvasElement | null;
  const view = LAppDelegate.getInstance().getView();
  if (!canvas || !view || canvas.clientWidth <= 0 || canvas.clientHeight <= 0) {
    return null;
  }
  const dprX = canvas.width / canvas.clientWidth;
  const dprY = canvas.height / canvas.clientHeight;
  const previousX = (previousClientX - canvas.getBoundingClientRect().left) * dprX;
  const previousY = (previousClientY - canvas.getBoundingClientRect().top) * dprY;
  const currentX = (event.clientX - canvas.getBoundingClientRect().left) * dprX;
  const currentY = (event.clientY - canvas.getBoundingClientRect().top) * dprY;
  return {
    x: view.transformScreenX(currentX) - view.transformScreenX(previousX),
    y: view.transformScreenY(currentY) - view.transformScreenY(previousY),
  };
}

function isModelPanGesture(event: PointerEvent): boolean {
  return event.isPrimary && event.button === 0 && event.altKey;
}

function clampModelInteractionValue(value: number): number {
  return Math.max(-1, Math.min(1, value));
}

function clearModelInteraction(): void {
  const model = LAppLive2DManager.getExistingInstance()?.getModel(0);
  model?.setDragging(0, 0);
  modelInteractionPointerId = null;
  modelInteractionHitArea = null;
  modelInteractionDragged = false;
  modelInteractionStartScreenX = 0;
  modelInteractionStartScreenY = 0;
}

function updateModelInteractionDrag(event: PointerEvent): void {
  if (modelInteractionPointerId !== event.pointerId) {
    return;
  }

  const deltaX = event.screenX - modelInteractionStartScreenX;
  const deltaY = event.screenY - modelInteractionStartScreenY;
  if (
    !modelInteractionDragged
    && Math.hypot(deltaX, deltaY) < MODEL_INTERACTION_DRAG_THRESHOLD_PX
  ) {
    return;
  }

  modelInteractionDragged = true;
  const model = LAppLive2DManager.getExistingInstance()?.getModel(0);
  model?.setDragging(
    clampModelInteractionValue(deltaX / MODEL_INTERACTION_DRAG_SCALE_PX),
    clampModelInteractionValue(-deltaY / MODEL_INTERACTION_DRAG_SCALE_PX),
  );
}

function updatePointerHitTest(event: MouseEvent): void {
  if (modelPanPointerId !== null || modelInteractionPointerId !== null) {
    return;
  }

  const now = performance.now();
  if (now - lastPointerHitTestAt < POINTER_HIT_TEST_INTERVAL_MS) {
    return;
  }
  lastPointerHitTestAt = now;

  const model = LAppLive2DManager.getInstance().getModel(0);
  const coordinates = getPointerModelCoordinates(event);

  if (!coordinates) {
    updateMouseIgnoreState(true);
    return;
  }

  const isHit = model?.anyHitTestWithFallback(coordinates.x, coordinates.y) ?? false;
  updateMouseIgnoreState(!isHit);
}

async function syncInitialPointerHitTest(): Promise<void> {
  const getPetCursorTarget = (window as any).ag99desktop?.getPetCursorTarget;
  if (typeof getPetCursorTarget !== "function") {
    return;
  }

  try {
    const target = await getPetCursorTarget();
    if (
      !target
      || !Number.isFinite(target.localX)
      || !Number.isFinite(target.localY)
    ) {
      return;
    }

    lastPointerHitTestAt = 0;
    updatePointerHitTest({
      clientX: target.localX,
      clientY: target.localY,
    } as MouseEvent);
  } catch (error) {
    console.warn("[Live2D] initial pointer hit test failed.", error);
  }
}

function finishModelInteraction(event: PointerEvent, cancelled: boolean): void {
  if (modelInteractionPointerId !== event.pointerId) {
    return;
  }

  const model = LAppLive2DManager.getExistingInstance()?.getModel(0);
  if (!cancelled && !modelInteractionDragged) {
    model?.triggerPointerTap(modelInteractionHitArea);
  }
  clearModelInteraction();
}

function finishModelPan(): void {
  if (modelPanPointerId === null) return;
  const view = LAppDelegate.getInstance().getView();
  if (view) {
    saveModelViewOffsetX(view.getViewTranslateX());
    saveModelViewOffsetY(view.getViewTranslateY());
  }
  modelPanPointerId = null;
  updateMouseIgnoreState(true);
}

function applyMouseIgnoreState(ignore: boolean): void {
  if (!setIgnoreMouseEventsBridge) {
    return;
  }

  lastIgnoreMouseEventsValue = ignore;
  setIgnoreMouseEventsBridge(ignore);
}

function updateMouseIgnoreState(ignore: boolean): void {
  if (!setIgnoreMouseEventsBridge) {
    return;
  }

  const desktopWindow = window as Window & {
    __ag99PetWindowDragging?: boolean;
    __ag99PetWindowPointerPending?: boolean;
  };
  if (desktopWindow.__ag99PetWindowDragging || desktopWindow.__ag99PetWindowPointerPending) {
    return;
  }

  if (modelPanPointerId !== null) {
    return;
  }

  if (lastIgnoreMouseEventsValue === ignore) {
    return;
  }

  applyMouseIgnoreState(ignore);
}

function cleanupHitTestPointerHandlers(): void {
  flushModelViewScaleSave();
  clearModelInteraction();
  finishModelPan();
  if (boundPointerTarget && boundPointerMoveHandler) {
    boundPointerTarget.removeEventListener("pointermove", boundPointerMoveHandler);
  }
  if (boundMouseMoveHandler) {
    document.removeEventListener("mousemove", boundMouseMoveHandler);
  }
  if (boundPointerTarget && boundPointerDownHandler) {
    boundPointerTarget.removeEventListener("pointerdown", boundPointerDownHandler);
  }
  if (boundPointerTarget && boundPointerUpHandler) {
    boundPointerTarget.removeEventListener("pointerup", boundPointerUpHandler);
  }
  if (boundPointerTarget && boundPointerCancelHandler) {
    boundPointerTarget.removeEventListener("pointercancel", boundPointerCancelHandler);
  }
  if (boundPointerTarget && boundLostPointerCaptureHandler) {
    boundPointerTarget.removeEventListener(
      "lostpointercapture",
      boundLostPointerCaptureHandler,
    );
  }
  if (boundPointerTarget && boundWheelHandler) {
    boundPointerTarget.removeEventListener("wheel", boundWheelHandler);
  }
  if (boundScaleStorageHandler) {
    window.removeEventListener("storage", boundScaleStorageHandler);
  }

  boundPointerTarget = null;
  boundMouseMoveHandler = null;
  boundPointerMoveHandler = null;
  boundPointerDownHandler = null;
  boundPointerUpHandler = null;
  boundPointerCancelHandler = null;
  boundLostPointerCaptureHandler = null;
  boundWheelHandler = null;
  boundScaleStorageHandler = null;
  delete (window as any).__ag99SetPetMouseIgnoreState;
  delete (window as any).__ag99PetWindowPointerPending;
  setIgnoreMouseEventsBridge = null;
  lastIgnoreMouseEventsValue = null;
  lastPointerHitTestAt = 0;
}

/**
 * Initialize the Live2D application
 */
export function initializeLive2D(): Promise<void> {
  if (currentInitializationPromise) {
    return currentInitializationPromise;
  }
  currentInitializationPromise = initializeLive2DOnce().finally(() => {
    currentInitializationPromise = null;
  });
  return currentInitializationPromise;
}

export function cancelLive2DInitialization(
  reason = "live2d_model_load_cancelled",
): boolean {
  return cancelCurrentLive2DModelLoad(reason);
}

export function releaseLive2D(
  reason = "live2d_renderer_released",
): void {
  cancelCurrentLive2DModelLoad(reason);
  cleanupHitTestPointerHandlers();
  const releaseErrors: unknown[] = [];
  try {
    LAppDelegate.releaseInstance();
  } catch (error) {
    console.error("[Live2D] delegate release failed.", error);
    releaseErrors.push(error);
  }
  try {
    LAppGlManager.releaseInstance();
  } catch (error) {
    console.error("[Live2D] WebGL manager release failed.", error);
    releaseErrors.push(error);
  }
  delete (window as any).getLive2DManager;
  delete window.getLAppAdapter;
  if (releaseErrors.length > 0) {
    throw releaseErrors[0];
  }
}

async function initializeLive2DOnce(): Promise<void> {
  isInitializingLive2D = true;

  const finishInitialize = () => {
    isInitializingLive2D = false;
  };

  // Release the previous Cubism instance before assigning the next load
  // generation, so stale model teardown cannot cancel the new generation.
  releaseLive2D("live2d_model_load_replaced");

  const loadGeneration = beginLive2DModelLoad();

  console.log(
    "Initializing Live2D with resourcePath:",
    LAppDefine.ResourcesPath
  );
  console.log("Model directories:", LAppDefine.ModelDir);

  const canvasElement = document.getElementById('canvas');
  if (!canvasElement) {
    const reason = 'live2d_canvas_missing';
    markLive2DModelFailed(loadGeneration, reason);
    finishInitialize();
    throw new Error(reason);
  }

  if (
    !LAppGlManager.getInstance() ||
    !LAppDelegate.getInstance().initialize()
  ) {
    const reason = "live2d_framework_initialization_failed";
    markLive2DModelFailed(loadGeneration, reason);
    finishInitialize();
    throw new Error(reason);
  }

  LAppDelegate.getInstance().run();

  (window as any).getLive2DManager = () => LAppLive2DManager.getInstance();

  // Make sure LAppAdapter is available globally
  if (!window.getLAppAdapter) {
    console.log('Setting up getLAppAdapter function');
    window.getLAppAdapter = () => LAppAdapter.getInstance();
  }

  const setIgnoreMouseEvents = (window as any).ag99desktop?.setIgnoreMouseEvents;
  if (typeof setIgnoreMouseEvents === 'function') {
    setIgnoreMouseEventsBridge = setIgnoreMouseEvents;
    (window as any).__ag99SetPetMouseIgnoreState = applyMouseIgnoreState;
    const parent = document.getElementById("live2d");

    if (parent) {
      boundPointerTarget = parent;
    }

    // Electron's `setIgnoreMouseEvents(true, { forward: true })` forwards
    // ordinary mousemove events while the transparent window is ignored.
    // Use that event to perform the hit test and re-enable the window before
    // expecting pointerdown/pointerup.
    boundMouseMoveHandler = (e: MouseEvent) => {
      updatePointerHitTest(e);
    };

    boundPointerMoveHandler = (e: PointerEvent) => {
      if (modelPanPointerId === e.pointerId) {
        const delta = getPointerDeviceDelta(e, modelPanLastClientX, modelPanLastClientY);
        if (delta) {
          LAppDelegate.getInstance().getView()?.adjustViewTranslate(delta.x, delta.y);
        }
        modelPanLastClientX = e.clientX;
        modelPanLastClientY = e.clientY;
        return;
      }

      updateModelInteractionDrag(e);
      if (modelInteractionPointerId !== null) {
        return;
      }
      updatePointerHitTest(e);
    };

    boundPointerDownHandler = (e: PointerEvent) => {
      const target = boundPointerTarget;
      if (
        !target || !e.isPrimary || e.button !== 0
        || modelPanPointerId !== null || modelInteractionPointerId !== null
      ) {
        return;
      }

      const model = LAppLive2DManager.getInstance().getModel(0);
      const coordinates = getPointerModelCoordinates(e);
      if (!model || !coordinates) {
        return;
      }

      const hitAreaName = model.anyhitTest(coordinates.x, coordinates.y);
      if (hitAreaName === null && !model.isHitOnModel(coordinates.x, coordinates.y)) {
        return;
      }

      // The window drag handler may already have captured the same pointer on this target.
      if (!target.hasPointerCapture(e.pointerId)) {
        target.setPointerCapture(e.pointerId);
      }

      if (isModelPanGesture(e)) {
        modelPanPointerId = e.pointerId;
        modelPanLastClientX = e.clientX;
        modelPanLastClientY = e.clientY;
        e.preventDefault();
        e.stopPropagation();
        applyMouseIgnoreState(false);
        return;
      }

      modelInteractionPointerId = e.pointerId;
      modelInteractionHitArea = hitAreaName;
      modelInteractionStartScreenX = e.screenX;
      modelInteractionStartScreenY = e.screenY;
      modelInteractionDragged = false;
    };

    boundPointerUpHandler = (e: PointerEvent) => {
      if (modelPanPointerId === e.pointerId) {
        if (boundPointerTarget?.hasPointerCapture(e.pointerId)) {
          boundPointerTarget.releasePointerCapture(e.pointerId);
        }
        finishModelPan();
      }
      finishModelInteraction(e, false);
    };

    boundPointerCancelHandler = (e: PointerEvent) => {
      if (modelPanPointerId === e.pointerId) {
        if (boundPointerTarget?.hasPointerCapture(e.pointerId)) {
          boundPointerTarget.releasePointerCapture(e.pointerId);
        }
        finishModelPan();
      }
      finishModelInteraction(e, true);
    };

    boundLostPointerCaptureHandler = (e: PointerEvent) => {
      if (modelPanPointerId === e.pointerId) {
        finishModelPan();
      }
      finishModelInteraction(e, true);
    };

    boundWheelHandler = (e: WheelEvent) => {
      const view = LAppDelegate.getInstance().getView();
      const model = LAppLive2DManager.getInstance().getModel(0);
      const coordinates = getPointerModelCoordinates(e);
      if (!view || !coordinates || !model?.anyHitTestWithFallback(coordinates.x, coordinates.y)) {
        return;
      }
      e.preventDefault();
      const pixelDelta = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 120 : 1);
      const factor = Math.exp(-Math.max(-240, Math.min(240, pixelDelta)) * 0.001);
      view.setViewScale(view.getViewScale() * factor);
      scheduleModelViewScaleSave(view.getViewScale());
    };
    boundScaleStorageHandler = (e: StorageEvent) => {
      if (e.key === MODEL_VIEW_SCALE_KEY) {
        LAppDelegate.getInstance().getView()?.setViewScale(loadModelViewScale());
      }
      if (e.key === MODEL_VIEW_OFFSET_X_KEY || e.key === MODEL_VIEW_OFFSET_Y_KEY) {
        LAppDelegate.getInstance().getView()?.setViewTranslate(
          loadModelViewOffsetX(),
          loadModelViewOffsetY(),
        );
      }
    };

    if (boundPointerTarget && boundPointerMoveHandler) {
      boundPointerTarget.addEventListener("pointermove", boundPointerMoveHandler);
    }
    if (boundMouseMoveHandler) {
      document.addEventListener("mousemove", boundMouseMoveHandler);
    }
    if (boundPointerTarget && boundPointerDownHandler) {
      boundPointerTarget.addEventListener("pointerdown", boundPointerDownHandler);
    }
    if (boundPointerTarget && boundPointerUpHandler) {
      boundPointerTarget.addEventListener("pointerup", boundPointerUpHandler);
    }
    if (boundPointerTarget && boundPointerCancelHandler) {
      boundPointerTarget.addEventListener("pointercancel", boundPointerCancelHandler);
    }
    if (boundPointerTarget && boundLostPointerCaptureHandler) {
      boundPointerTarget.addEventListener(
        "lostpointercapture",
        boundLostPointerCaptureHandler,
      );
    }
    if (boundPointerTarget && boundWheelHandler) {
      boundPointerTarget.addEventListener("wheel", boundWheelHandler, { passive: false });
    }
    window.addEventListener("storage", boundScaleStorageHandler);
  }

  try {
    await waitForLive2DModelLoad(loadGeneration);
    void syncInitialPointerHitTest();
  } finally {
    finishInitialize();
  }
}

/**
 * 終了時の処理
 * 结束时的处理
 */
window.addEventListener(
  "beforeunload",
  (): void => {
    releaseLive2D("live2d_window_unloaded");
  },
  { passive: true }
);

/**
 * Process when changing screen size.
 */
window.addEventListener(
  "resize",
  () => {
    if (LAppDefine.CanvasSize === "auto") {
      LAppDelegate.getInstance().onResize();
    }
  },
  { passive: true }
);

// Make the initialization function available globally
(window as any).initializeLive2D = initializeLive2D;
