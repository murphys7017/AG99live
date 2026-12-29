<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import type {
  PmxAvatarRuntime,
  PmxRuntimeLoadResult,
  PmxRuntimeStatus,
} from "../avatar3d/index.js";

const DEFAULT_MODEL_PATH =
  "C:\\Users\\Administrator\\Downloads\\models\\姬辰星-云篆\\姬辰星-云篆.pmx";
const DEFAULT_MODEL_ID = "姬辰星-云篆";
const DEFAULT_PROFILE_REVISION = 2;

const canvasRef = ref<HTMLCanvasElement | null>(null);
const modelPath = ref(DEFAULT_MODEL_PATH);
const status = ref<PmxRuntimeStatus>("idle");
const error = ref("");
const loadResult = ref<PmxRuntimeLoadResult | null>(null);
let runtime: PmxAvatarRuntime | null = null;

function normalizeModelUrl(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) {
    throw new Error("PMX 文件路径不能为空。");
  }
  if (/^https?:\/\//i.test(trimmed) || /^file:\/\//i.test(trimmed)) {
    return encodeURI(trimmed);
  }
  const windowsPath = trimmed.replace(/\\/g, "/");
  if (!/^[A-Za-z]:\//.test(windowsPath)) {
    throw new Error("请输入 Windows 绝对路径，或 file:/// URL。");
  }
  return encodeURI(`file:///${windowsPath}`);
}

function inferModelId(value: string): string {
  const normalized = value.replace(/\\/g, "/");
  const pathSegments = normalized.split("/");
  const fileName = pathSegments[pathSegments.length - 1] ?? DEFAULT_MODEL_ID;
  return fileName.replace(/\.pmx$/i, "") || DEFAULT_MODEL_ID;
}

function updateStatus(): void {
  status.value = runtime?.status ?? "idle";
}

async function loadModel(): Promise<void> {
  if (!runtime) {
    error.value = "PMX 预览运行时尚未初始化。";
    return;
  }

  error.value = "";
  loadResult.value = null;
  try {
    const modelUrl = normalizeModelUrl(modelPath.value);
    const modelId = inferModelId(modelPath.value);
    loadResult.value = await runtime.load({
      modelId,
      modelUrl,
      profileId: `${modelId}.pmx.profile.v1`,
      profileRevision: DEFAULT_PROFILE_REVISION,
      profileStatus: "resolved",
    });
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  } finally {
    updateStatus();
  }
}

function releaseModel(): void {
  if (!runtime) return;
  runtime.releaseLoadedModelForPreview();
  loadResult.value = null;
  error.value = "";
  updateStatus();
}

onMounted(async () => {
  try {
    const { PmxAvatarRuntime } = await import("../avatar3d/index.js");
    if (!canvasRef.value) return;
    runtime = new PmxAvatarRuntime({
      canvas: canvasRef.value,
    });
    updateStatus();
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
    status.value = "failed";
  }
});

onBeforeUnmount(() => {
  runtime?.dispose();
  runtime = null;
});
</script>

<template>
  <section class="settings-section pmx-preview">
    <header class="settings-section__header">
      <p>06 / PMX 3D</p>
      <div>
        <h2>PMX 模型预览</h2>
        <span>用于确认模型资源、纹理、摄像机和生命周期。不会替换当前 Live2D 桌宠。</span>
      </div>
    </header>

    <div class="settings-grid">
      <article class="settings-card settings-card--wide">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">固定样例</p>
            <h2>姬辰星-云篆</h2>
          </div>
          <span class="settings-card__badge">{{ status }}</span>
        </div>

        <label class="settings-card__field">
          <span>PMX 文件路径</span>
          <input
            v-model="modelPath"
            class="settings-card__input"
            type="text"
            spellcheck="false"
            @keyup.enter="void loadModel()"
          />
        </label>

        <div class="settings-card__actions">
          <button
            type="button"
            class="settings-card__button"
            :disabled="status === 'loading'"
            @click="void loadModel()"
          >
            {{ status === "loading" ? "加载中…" : "加载 PMX" }}
          </button>
          <button
            type="button"
            class="settings-card__button settings-card__button--ghost"
            :disabled="status === 'loading'"
            @click="releaseModel"
          >
            释放模型
          </button>
        </div>

        <p v-if="error" class="settings-card__hint settings-card__hint--error">
          {{ error }}
        </p>
        <p v-else class="settings-card__hint">
          当前预览只验证 PMX 加载和渲染，不启用动作、口型、物理和 2D/3D 切换。
        </p>
        <p v-if="loadResult" class="settings-card__hint">
          {{ loadResult.meshCount }} 个网格，{{ loadResult.materialCount }} 个材质，Profile revision
          {{ loadResult.profileRevision }}。
        </p>
      </article>

      <article class="settings-card settings-card--wide pmx-preview__canvas-card">
        <canvas ref="canvasRef" class="pmx-preview__canvas"></canvas>
      </article>
    </div>
  </section>
</template>

<style scoped>
.pmx-preview__canvas-card {
  min-height: 520px;
  padding: 12px;
  background: rgba(23, 28, 43, 0.94);
}

.pmx-preview__canvas {
  display: block;
  width: 100%;
  height: 500px;
  min-height: 320px;
  border-radius: 18px;
  background:
    radial-gradient(circle at 50% 30%, rgba(93, 134, 202, 0.28), transparent 42%),
    linear-gradient(180deg, #202941, #0d1220);
}

.settings-card__hint--error {
  color: #9a3f3f;
}
</style>
