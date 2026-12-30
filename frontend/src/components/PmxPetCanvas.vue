<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch, toRef } from "vue";
import { resolvePmxModelUrl } from "../avatar3d/selection";
import type {
  PmxAvatarRuntime,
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

const props = defineProps<{
  modelPath: string;
  httpBaseUrl: string;
  idleEnabled: boolean;
}>();
const emit = defineEmits<{
  "renderer-status-change": [status: PresenceRendererStatus];
}>();

const canvasRef = ref<HTMLCanvasElement | null>(null);
const status = ref<PmxRuntimeStatus>("idle");
const renderError = ref("");
let runtime: PmxAvatarRuntime | null = null;
let loadRevision = 0;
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
  handlePointerDown,
  handlePointerMove,
  handlePointerUp,
  handlePointerCancel,
} = usePetWindowDrag();

function toPresenceStatus(value: PmxRuntimeStatus): PresenceRendererStatus {
  if (value === "failed") return "error";
  if (value === "disposed") return "idle";
  return value;
}

function updateStatus(): void {
  status.value = runtime?.status ?? "idle";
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
    }
  }
}

onMounted(async () => {
  try {
    const { PmxAvatarRuntime } = await import("../avatar3d/index.js");
    if (!canvasRef.value) return;
    runtime = await PmxAvatarRuntime.create({ canvas: canvasRef.value });
    desktopRuntime.bindPmxRuntime(runtime);
    applyIdlePreferences();
    applyPresentationSettings();
    window.addEventListener("storage", handlePresentationPreferenceChanged);
    updateStatus();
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
  () => applyIdlePreferences(),
);

watch(pmxIdlePreferences, () => applyIdlePreferences(), { deep: true });

onBeforeUnmount(() => {
  loadRevision += 1;
  window.removeEventListener("storage", handlePresentationPreferenceChanged);
  runtime?.dispose();
  desktopRuntime.bindPmxRuntime(null);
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
        @lostpointercapture="finishWindowDrag"
      >
        <canvas ref="canvasRef" class="desktop-pet__canvas"></canvas>
      </div>
      <p v-if="renderError" class="desktop-pet__error">{{ renderError }}</p>
      <p v-else-if="status === 'loading'" class="desktop-pet__status">3D 模型加载中…</p>
    </div>
  </section>
</template>
