<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch, toRef } from "vue";
import { resolvePmxModelUrl } from "../avatar3d/selection";
import type {
  PmxAvatarRuntime,
  PmxGestureKind,
  PmxRuntimeStatus,
} from "../avatar3d/index.js";
import type { PresenceRendererStatus } from "../presence/presenceStateStore";
import { usePetWindowDrag } from "../app/usePetWindowDrag";
import { useSpoutFramePublisher } from "../spout/useSpoutFramePublisher";
import { useSpoutSettings } from "../spout/useSpoutSettings";
import {
  loadModelViewOffsetX,
  loadModelViewOffsetY,
  loadModelViewScale,
  MODEL_VIEW_OFFSET_X_KEY,
  MODEL_VIEW_OFFSET_Y_KEY,
  MODEL_VIEW_SCALE_KEY,
} from "../app/petPreferences";
import { usePmxIdlePreferences } from "../avatar3d/pmxIdlePreferences";
import { usePetDesktopRuntime } from "../app/usePetDesktopRuntime";
import { desktopHostPort } from "../desktop-bridge/desktopHostPort.js";

const props = defineProps<{
  modelPath: string;
  httpBaseUrl: string;
  idleEnabled: boolean;
}>();
const SLEEP_AFTER_IDLE_MS = 5 * 60 * 1000;
const emit = defineEmits<{
  "renderer-status-change": [status: PresenceRendererStatus];
}>();

const canvasRef = ref<HTMLCanvasElement | null>(null);
const status = ref<PmxRuntimeStatus>("idle");
const renderError = ref("");
let runtime: PmxAvatarRuntime | null = null;
let loadRevision = 0;
let lastPointerHitTestAt = 0;
let lastDragSample: { x: number; y: number; at: number } | null = null;
let pointerTapCandidate = false;
let pointerTapGesture: PmxGestureKind | null = null;
let sleepTimer: ReturnType<typeof setTimeout> | null = null;
const modelViewScale = ref(loadModelViewScale());
const modelViewOffsetX = ref(loadModelViewOffsetX());
const modelViewOffsetY = ref(loadModelViewOffsetY());
const { preferences: pmxIdlePreferences } = usePmxIdlePreferences();
const desktopRuntime = usePetDesktopRuntime();

const { config: spoutConfig } = useSpoutSettings();
useSpoutFramePublisher(
  canvasRef,
  toRef(spoutConfig, "enabled"),
  toRef(spoutConfig, "fps"),
  toRef(spoutConfig, "scale"),
);
const {
  isDragging,
  finishWindowDrag,
  handlePointerDown: handleDragPointerDown,
  handlePointerMove: handleDragPointerMove,
  handlePointerUp: handlePointerUpFromDrag,
  handlePointerCancel: handlePointerCancelFromDrag,
} = usePetWindowDrag();

function isPetWindowInteractionLocked(): boolean {
  const targetWindow = window as Window & {
    __ag99PetWindowDragging?: boolean;
    __ag99PetWindowPointerPending?: boolean;
  };
  return Boolean(
    targetWindow.__ag99PetWindowDragging
    || targetWindow.__ag99PetWindowPointerPending,
  );
}

function clearSleepTimer(): void {
  if (sleepTimer !== null) {
    clearTimeout(sleepTimer);
    sleepTimer = null;
  }
}

function hasPresenceActivity(): boolean {
  const snapshot = desktopRuntime.presenceSnapshot.value;
  return snapshot.playback === "speaking"
    || snapshot.conversationPhase === "preparing"
    || snapshot.conversationPhase === "thinking"
    || snapshot.conversationPhase === "speaking"
    || snapshot.conversationPhase === "settling"
    || snapshot.microphone.status === "capturing"
    || snapshot.attentionTarget === "cursor";
}

function scheduleSleep(): void {
  clearSleepTimer();
  if (!runtime || status.value !== "ready" || !props.idleEnabled || hasPresenceActivity()) {
    runtime?.setSleeping(false);
    return;
  }
  sleepTimer = setTimeout(() => {
    sleepTimer = null;
    if (
      runtime
      && status.value === "ready"
      && props.idleEnabled
      && !hasPresenceActivity()
    ) {
      runtime.setSleeping(true);
    }
  }, SLEEP_AFTER_IDLE_MS);
}

function wakeFromActivity(): boolean {
  const wasSleeping = runtime?.actionState === "sleep";
  runtime?.setSleeping(false);
  scheduleSleep();
  return wasSleeping;
}

function updatePointerHitTest(event: PointerEvent, force = false): void {
  const api = desktopHostPort.getApi();
  if (!api || isPetWindowInteractionLocked()) {
    return;
  }
  if (!runtime || status.value !== "ready") {
    api.setIgnoreMouseEvents(true);
    return;
  }

  const now = performance.now();
  if (!force && now - lastPointerHitTestAt < 32) {
    return;
  }
  lastPointerHitTestAt = now;

  const canvas = canvasRef.value;
  if (!canvas) {
    api.setIgnoreMouseEvents(true);
    return;
  }

  const bounds = canvas.getBoundingClientRect();
  const hit = runtime.hitTest(
    event.clientX - bounds.left,
    event.clientY - bounds.top,
  );
  api.setIgnoreMouseEvents(!hit);
}

function handlePointerDown(event: PointerEvent): void {
  const wokeFromSleep = wakeFromActivity();
  handleDragPointerDown(event);
  pointerTapCandidate = false;
  pointerTapGesture = null;
  lastDragSample = {
    x: event.screenX,
    y: event.screenY,
    at: performance.now(),
  };
  runtime?.setDragMotion(null);
  if (
    event.button === 0
    && event.isPrimary
    && !event.altKey
  ) {
    pointerTapCandidate = true;
    pointerTapGesture = wokeFromSleep ? "stretch" : "nod";
    runtime?.requestAction("touch");
  }
}

function handlePointerMove(event: PointerEvent): void {
  handleDragPointerMove(event);
  if (isDragging.value) {
    pointerTapCandidate = false;
    pointerTapGesture = null;
    runtime?.requestAction("drag");
    const now = performance.now();
    const previous = lastDragSample;
    if (previous) {
      const elapsed = Math.max(1, now - previous.at);
      const distance = Math.hypot(
        event.screenX - previous.x,
        event.screenY - previous.y,
      );
      runtime?.setDragMotion({
        horizontal: (event.screenX - previous.x) / 80,
        vertical: (event.screenY - previous.y) / 80,
        speed: Math.min(1, distance / elapsed * 0.8),
      });
    }
    lastDragSample = {
      x: event.screenX,
      y: event.screenY,
      at: now,
    };
  }
  updatePointerHitTest(event);
}

function handlePointerUp(event: PointerEvent): void {
  const wasDragging = isDragging.value;
  const shouldTriggerTap = pointerTapCandidate && !wasDragging;
  const gesture = pointerTapGesture;
  const hadInteraction = wasDragging || isPetWindowInteractionLocked();
  handlePointerUpFromDrag(event);
  if (shouldTriggerTap) {
    runtime?.triggerTouchFeedback();
  }
  pointerTapCandidate = false;
  runtime?.setDragMotion(null);
  if (hadInteraction) {
    runtime?.releaseAction("pointer_up");
  }
  if (shouldTriggerTap) {
    const played = gesture ? runtime?.playGesture(gesture) : false;
    if (!played && gesture !== "nod") {
      runtime?.playGesture("nod");
    }
  }
  pointerTapGesture = null;
  updatePointerHitTest(event, true);
}

function handlePointerCancel(event: PointerEvent): void {
  const hadInteraction = isDragging.value || isPetWindowInteractionLocked();
  handlePointerCancelFromDrag(event);
  pointerTapCandidate = false;
  pointerTapGesture = null;
  runtime?.setDragMotion(null);
  if (hadInteraction) {
    runtime?.releaseAction("pointer_cancel");
  }
  updatePointerHitTest(event);
}

function handleLostPointerCapture(): void {
  finishWindowDrag();
  pointerTapCandidate = false;
  pointerTapGesture = null;
  runtime?.setDragMotion(null);
  runtime?.releaseAction("lost_pointer_capture");
}

function handlePointerLeave(): void {
  if (isPetWindowInteractionLocked()) {
    return;
  }
  desktopHostPort.getApi()?.setIgnoreMouseEvents(true);
}

async function syncCurrentPointerHitTest(): Promise<void> {
  const api = desktopHostPort.getApi();
  const canvas = canvasRef.value;
  const currentRuntime = runtime;
  if (!api || !canvas || !currentRuntime || currentRuntime !== runtime || status.value !== "ready") {
    return;
  }

  const target = await api.getPetCursorTarget?.();
  if (
    currentRuntime !== runtime
    || status.value !== "ready"
    || !target
    || !Number.isFinite(target.localX)
    || !Number.isFinite(target.localY)
  ) {
    api.setIgnoreMouseEvents(true);
    return;
  }

  const bounds = canvas.getBoundingClientRect();
  const hit = currentRuntime.hitTest(
    target.localX - bounds.left,
    target.localY - bounds.top,
  );
  api.setIgnoreMouseEvents(!hit);
}

function toPresenceStatus(value: PmxRuntimeStatus): PresenceRendererStatus {
  if (value === "failed") return "error";
  if (value === "disposed") return "idle";
  return value;
}

function updateStatus(): void {
  status.value = runtime?.status ?? "idle";
  if (status.value !== "ready") {
    clearSleepTimer();
    desktopHostPort.getApi()?.setIgnoreMouseEvents(true);
  }
  emit("renderer-status-change", toPresenceStatus(status.value));
}

function applyPresentationSettings(): void {
  runtime?.applyPresentationSettings({
    scale: modelViewScale.value,
    offsetX: modelViewOffsetX.value,
    offsetY: modelViewOffsetY.value,
  });
}

function applyIdlePreferences(): void {
  runtime?.setIdleEnabled(props.idleEnabled);
  runtime?.setIdlePreferences({
    style: pmxIdlePreferences.value.style,
    strength: pmxIdlePreferences.value.strength,
  });
}

function handlePresentationPreferenceChanged(event: StorageEvent): void {
  if (event.key === MODEL_VIEW_SCALE_KEY) {
    modelViewScale.value = loadModelViewScale();
  } else if (event.key === MODEL_VIEW_OFFSET_X_KEY) {
    modelViewOffsetX.value = loadModelViewOffsetX();
  } else if (event.key === MODEL_VIEW_OFFSET_Y_KEY) {
    modelViewOffsetY.value = loadModelViewOffsetY();
  } else {
    return;
  }
  applyPresentationSettings();
}

async function loadModel(): Promise<void> {
  const currentRuntime = runtime;
  const revision = ++loadRevision;
  if (!currentRuntime) return;

  renderError.value = "";
  try {
    const modelUrl = resolvePmxModelUrl(props.modelPath, props.httpBaseUrl);
    const loading = currentRuntime.load(modelUrl);
    updateStatus();
    await loading;
  } catch (error) {
    if (revision !== loadRevision || currentRuntime !== runtime) return;
    renderError.value = error instanceof Error ? error.message : String(error);
  } finally {
    if (revision === loadRevision && currentRuntime === runtime) {
      updateStatus();
      scheduleSleep();
      void syncCurrentPointerHitTest();
    }
  }
}

onMounted(async () => {
  try {
    const { PmxAvatarRuntime } = await import("../avatar3d/index.js");
    if (!canvasRef.value) return;
    runtime = await PmxAvatarRuntime.create({ canvas: canvasRef.value });
    desktopRuntime.bindPmxRuntime(runtime);
    desktopHostPort.getApi()?.setIgnoreMouseEvents(true);
    applyIdlePreferences();
    applyPresentationSettings();
    window.addEventListener("storage", handlePresentationPreferenceChanged);
    updateStatus();
    scheduleSleep();
    await loadModel();
  } catch (error) {
    renderError.value = error instanceof Error ? error.message : String(error);
    status.value = "failed";
    updateStatus();
  }
});

watch(
  () => [props.modelPath, props.httpBaseUrl] as const,
  () => {
    if (runtime?.status === "disposed") return;
    void loadModel();
  },
);

watch(
  () => props.idleEnabled,
  () => {
    applyIdlePreferences();
    scheduleSleep();
  },
);

watch(pmxIdlePreferences, () => applyIdlePreferences(), { deep: true });
watch(
  () => desktopRuntime.presenceSnapshot.value.revision,
  () => scheduleSleep(),
);

onBeforeUnmount(() => {
  loadRevision += 1;
  clearSleepTimer();
  window.removeEventListener("storage", handlePresentationPreferenceChanged);
  runtime?.dispose();
  desktopRuntime.bindPmxRuntime(null);
  desktopHostPort.getApi()?.setIgnoreMouseEvents(true);
  lastDragSample = null;
  pointerTapCandidate = false;
  pointerTapGesture = null;
  runtime = null;
});
</script>

<template>
  <section class="desktop-pet">
    <div class="desktop-pet__canvas-shell">
      <div
        class="desktop-pet__canvas-mount"
        :class="{ 'desktop-pet__canvas-mount--dragging': isDragging }"
        @pointerdown="handlePointerDown"
        @pointermove="handlePointerMove"
        @pointerup="handlePointerUp"
        @pointercancel="handlePointerCancel"
        @pointerleave="handlePointerLeave"
        @lostpointercapture="handleLostPointerCapture"
      >
        <canvas ref="canvasRef" class="desktop-pet__canvas"></canvas>
      </div>
      <p v-if="renderError" class="desktop-pet__error">{{ renderError }}</p>
      <p v-else-if="status === 'loading'" class="desktop-pet__status">3D 模型加载中…</p>
    </div>
  </section>
</template>
