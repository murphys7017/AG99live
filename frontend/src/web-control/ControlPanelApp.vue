<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import MotionLabActivityPanel from "../components/MotionLabActivityPanel.vue";
import ArdyMotionPreviewPanel from "../components/ArdyMotionPreviewPanel.vue";
import MotionTuningPanel from "../components/MotionTuningPanel.vue";
import ReactionActionCatalogPanel from "../components/ReactionActionCatalogPanel.vue";
import {
  buildReactionMotionIntent,
  type ReactionActionTemplate,
} from "../model-engine/ambient/reactionActionCatalog.js";
import SemanticAxisProfileEditor from "../components/SemanticAxisProfileEditor.vue";
import SettingsForm from "./SettingsForm.vue";
import FeaturesPanel from "./FeaturesPanel.vue";
import DesktopSettingsPanel from "./DesktopSettingsPanel.vue";
import HistoryPanel from "./HistoryPanel.vue";
import { useWebHistory } from "./useWebHistory";
import { useWebControlSettings } from "./useWebControlSettings";
import { useWebDesktopSettings } from "./useWebDesktopSettings";
import { useParameterExcludeKeywords } from "../action-lab/parameterExcludeKeywords";
import {
  type SettingsSaveResponse,
} from "./configSchema";
import type {
  MotionPreviewIntent,
  SemanticParameterPlan,
} from "../types/protocol";
import { useWebMotionLab } from "./useWebMotionLab.js";
import { useWebMotionTuning } from "./useWebMotionTuning.js";

type ControlSection = "overview" | "features" | "settings" | "profile" | "action-lab" | "history";
type AdapterSummary = {
  platform_id: string;
  platform_type: string;
  adapter_display_name: string;
  client_uid: string;
  client_nickname: string;
  host: string;
  websocket_port: number;
  http_port: number;
  speaker_name: string;
  auto_start_mic: boolean;
  connected: boolean;
  selected_model: string;
  available_models: string[];
};
type OverviewResponse = { platforms: AdapterSummary[] };
const section = ref<ControlSection>("overview");
const pageError = ref("");
const pageNotice = ref("");
const isLoading = ref(false);
const settingsSaving = ref(false);
const overview = ref<OverviewResponse>({ platforms: [] });
const featureRefreshKey = ref(0);
const selectedPlatformId = ref("");
const selectedModelName = ref("");
const COMPANION_CONFIG_SECTIONS = new Set([
  "passive_behavior",
  "focus_companion",
]);
const GLOBAL_WEATHER_CONFIG_FIELDS = new Set([
  "api_host",
  "auth_method",
  "api_key",
  "jwt_key_id",
  "jwt_issuer",
  "jwt_project_id",
  "jwt_private_key",
  "latitude",
  "longitude",
  "location_label",
  "refresh_minutes",
]);
let overviewLoadRevision = 0;
const {
  excludedParameterKeywordsText,
  persistParameterExcludeKeywords,
  resetParameterExcludeKeywords,
} = useParameterExcludeKeywords();

const activePlatform = computed(() =>
  overview.value.platforms.find((item) => item.platform_id === selectedPlatformId.value) ?? null,
);
const activeTitle = computed(() => ({
  overview: "运行概况",
  features: "陪伴功能",
  settings: "系统设置",
  profile: "Profile Editor",
  "action-lab": "动作实验室",
  history: "对话历史",
}[section.value]));
const modelNameOptions = computed(() => activePlatform.value?.available_models ?? []);
const systemConfigSections = computed(() =>
  configSections.value
    .filter((section) => !COMPANION_CONFIG_SECTIONS.has(section.key))
    .map((section) => {
      if (section.key !== "weather") return section;
      return {
        ...section,
        fields: section.fields.filter((field) => GLOBAL_WEATHER_CONFIG_FIELDS.has(field.key)),
      };
    })
    .filter((section) => section.fields.length > 0),
);

function pageBridge() {
  const bridge = window.AstrBotPluginView;
  if (!bridge) {
    throw new Error("请从 AstrBot 控制面板的 AG99live 插件页面打开此界面。");
  }
  return bridge;
}

async function apiGet<T>(path: string, params?: Record<string, string | number | boolean>): Promise<T> {
  const bridge = pageBridge();
  await bridge.ready();
  return bridge.apiGet<T>(path, params);
}

async function apiPost<T>(path: string, body: unknown): Promise<T> {
  const bridge = pageBridge();
  await bridge.ready();
  return bridge.apiPost<T>(path, body);
}

const {
  settings,
  savedSettings,
  configSections,
  configProviders,
  sttProviders,
  settingsFieldError,
  settingsFieldErrorCode,
  settingsPatch,
  settingsDirty,
  loadConfigSchema,
  loadSettings,
  applyFieldChange,
  message,
  labelFor,
  descriptionFor,
} = useWebControlSettings({ get: apiGet });
const {
  desktopSettings,
  desktopSettingEntries,
  desktopBusy,
  desktopError,
  loadDesktopSettings,
  refreshDesktopSettings,
  queueDesktopWrite,
} = useWebDesktopSettings(selectedPlatformId, section, { get: apiGet, post: apiPost });

const history = useWebHistory(selectedPlatformId, computed(() => section.value === "history"), {
  get: apiGet,
});

function showError(error: unknown): void {
  pageError.value = error instanceof Error ? error.message : String(error);
  pageNotice.value = "";
}

function showNotice(notice: string): void {
  pageError.value = "";
  pageNotice.value = notice;
}

function resetMessage(): void {
  pageError.value = "";
  pageNotice.value = "";
}

const motionTuning = useWebMotionTuning({
  platformId: selectedPlatformId,
  activeModelName: computed(() => activePlatform.value?.selected_model ?? ""),
  selectedModelName,
  api: { get: apiGet, post: apiPost },
  callbacks: { showError, showNotice },
});
const {
  deleteSample,
  loadProfile,
  loadSamples,
  profile,
  profileSaveResult,
  samples: motionTuningSamples,
  samplesStatus: motionTuningStatus,
  saveProfile,
  saveSample,
} = motionTuning;
const ardyPreviewProfile = computed(() => {
  const model = activePlatform.value?.selected_model;
  const current = profile.value;
  return model && model === selectedModelName.value && current?.model_id === model
    && current.status !== "stale" ? current : null;
});
const {
  connected: motionLabConnected,
  events: motionLabEvents,
  playbackRecords: motionPlaybackRecords,
  previewMotion,
  previewArdyMotion,
  ardyPreviewStatus,
  previewPending: motionPreviewPending,
  previewStatus: motionPreviewStatus,
  status: motionLabStatus,
} = useWebMotionLab({
  platformId: selectedPlatformId,
  ardyPreviewProfile,
  active: computed(() => section.value === "action-lab"),
  api: { post: apiPost },
});

async function loadOverview(): Promise<void> {
  const revision = ++overviewLoadRevision;
  isLoading.value = true;
  resetMessage();
  try {
    const nextOverview = await apiGet<OverviewResponse>("control/overview");
    if (revision !== overviewLoadRevision) return;
    overview.value = nextOverview;
    if (!overview.value.platforms.some((item) => item.platform_id === selectedPlatformId.value)) {
      selectedPlatformId.value = overview.value.platforms[0]?.platform_id ?? "";
    }
    await loadConfigSchema(() => revision === overviewLoadRevision);
    if (revision !== overviewLoadRevision) return;
    await loadSettings(() => revision === overviewLoadRevision);
    if (revision !== overviewLoadRevision) return;
    await loadDesktopSettings();
    if (revision !== overviewLoadRevision) return;
    if (selectedPlatformId.value) {
      await Promise.all([loadProfile(), loadSamples()]);
      if (revision === overviewLoadRevision && section.value === "history") {
        await history.refresh();
      }
    }
  } catch (error) {
    if (revision === overviewLoadRevision) showError(error);
  } finally {
    if (revision === overviewLoadRevision) isLoading.value = false;
  }
}

function refreshCurrentPage(): void {
  featureRefreshKey.value += 1;
  void loadOverview();
}

async function saveSettings(): Promise<void> {
  settingsSaving.value = true;
  resetMessage();
  try {
    const response = await apiPost<SettingsSaveResponse>("control/settings", {
      settings: settingsPatch.value,
    });
    if (!response.ok) {
      settingsFieldError.value = response.error?.field ?? "";
      settingsFieldErrorCode.value = response.error?.code ?? "settings_value_invalid";
      pageError.value = "";
      pageNotice.value = "";
      if (!settingsFieldError.value) {
        pageError.value = message(
          `errors.${settingsFieldErrorCode.value}`,
          "配置未被保存。",
        );
      }
      return;
    }
    if (response.settings) {
      settings.value = JSON.parse(JSON.stringify(response.settings));
      savedSettings.value = JSON.parse(JSON.stringify(response.settings));
    }
    await Promise.all([loadOverviewSummary(), loadSettings()]);
    if (!pageError.value) {
      pageNotice.value = "AstrBot 插件配置已保存，Adapter 已刷新。";
    }
  } catch (error) {
    showError(error);
  } finally {
    settingsSaving.value = false;
  }
}

async function loadOverviewSummary(): Promise<void> {
  const revision = ++overviewLoadRevision;
  isLoading.value = true;
  try {
    const nextOverview = await apiGet<OverviewResponse>("control/overview");
    if (revision !== overviewLoadRevision) return;
    overview.value = nextOverview;
    if (!overview.value.platforms.some((item) => item.platform_id === selectedPlatformId.value)) {
      selectedPlatformId.value = overview.value.platforms[0]?.platform_id ?? "";
    }
  } finally {
    if (revision === overviewLoadRevision) isLoading.value = false;
  }
}

watch(section, () => {
  if (section.value === "action-lab") {
    const liveModelName = activePlatform.value?.selected_model;
    if (liveModelName && liveModelName !== selectedModelName.value) {
      selectedModelName.value = liveModelName;
      profile.value = null;
      void loadProfile();
    }
  }
});

function previewSemanticMotionIntent(intent: MotionPreviewIntent): void {
  void previewMotion({ motion: { ...intent } });
}

function handleSaveProfile(payload: Parameters<typeof saveProfile>[0]): void {
  resetMessage();
  void saveProfile(payload);
}

function previewReaction(template: ReactionActionTemplate): void {
  if (!profile.value) return;
  const intent = buildReactionMotionIntent(profile.value, template);
  if (!intent) {
    motionPreviewStatus.value = "当前模型缺少这个动作所需的语义轴。";
    return;
  }
  void previewMotion({ motion: { ...intent } });
}

function previewRecorded(plan: SemanticParameterPlan): void {
  void previewMotion({ motion: { ...plan } });
}

watch(selectedPlatformId, async (next, previous) => {
  if (next === previous) return;
  if (!next) return;
  selectedModelName.value = activePlatform.value?.selected_model ?? "";
  await Promise.all([
    loadProfile(),
    loadSamples(),
    loadDesktopSettings(),
  ]);
});

watch(selectedModelName, (next, previous) => {
  if (next && next !== previous && section.value === "profile") void loadProfile();
});
onMounted(() => void loadOverview());
</script>

<template>
  <main class="web-control-shell">
    <aside class="web-control-nav">
      <div class="web-control-brand">
        <span class="web-control-brand__mark">A</span>
        <div>
          <strong>AG99live</strong>
          <span>CONTROL PLANE</span>
        </div>
      </div>
      <nav aria-label="控制台导航">
        <button :aria-current="section === 'overview' ? 'page' : undefined" @click="section = 'overview'">概况</button>
        <button :aria-current="section === 'features' ? 'page' : undefined" @click="section = 'features'">陪伴功能</button>
        <button :aria-current="section === 'settings' ? 'page' : undefined" @click="section = 'settings'">系统设置</button>
        <button :aria-current="section === 'profile' ? 'page' : undefined" @click="section = 'profile'">Profile</button>
        <button :aria-current="section === 'action-lab' ? 'page' : undefined" @click="section = 'action-lab'">动作实验室</button>
        <button :aria-current="section === 'history' ? 'page' : undefined" @click="section = 'history'">对话历史</button>
      </nav>
      <div class="web-control-nav__footer">AstrBot Plugin Page</div>
    </aside>

    <section class="web-control-main">
      <header class="web-control-header">
        <div>
          <p>AG99LIVE / CONTROL</p>
          <h1>{{ activeTitle }}</h1>
        </div>
        <div class="web-control-header__tools">
          <label v-if="overview.platforms.length" class="web-control-platform-picker">
            <span>桌宠实例</span>
            <select v-model="selectedPlatformId" aria-label="选择桌宠实例">
              <option v-for="item in overview.platforms" :key="item.platform_id" :value="item.platform_id">
                实例 ID：{{ item.platform_id }} · 客户端：{{ item.client_uid || "未设置" }}
              </option>
            </select>
          </label>
          <button class="web-control-refresh" type="button" :disabled="isLoading" title="刷新" @click="refreshCurrentPage()">刷新</button>
        </div>
      </header>

      <div v-if="pageError" class="web-control-message web-control-message--error" role="alert">{{ pageError }}</div>
      <div v-else-if="pageNotice" class="web-control-message" role="status">{{ pageNotice }}</div>

      <section v-if="section === 'overview'" class="web-control-content">
        <div class="web-control-section-heading">
          <div><p>STATUS</p><h2>桌宠实例（Adapter）</h2></div>
        </div>
        <div v-if="overview.platforms.length" class="web-control-instance-list">
          <article v-for="item in overview.platforms" :key="item.platform_id" class="web-control-instance">
            <div>
              <span class="web-control-instance__state" :data-connected="item.connected"></span>
              <strong>桌宠实例 ID：{{ item.platform_id }}</strong>
              <span>{{ item.connected ? "桌面端已连接" : "等待桌面端连接" }}</span>
            </div>
            <dl>
              <div><dt>适配器类型</dt><dd>{{ item.adapter_display_name || item.platform_type || "olv_pet_adapter" }} <small>({{ item.platform_type || "olv_pet_adapter" }})</small></dd></div>
              <div><dt>桌面端客户端 ID（会话/发送者）</dt><dd>{{ item.client_uid || "未设置" }}</dd></div>
              <div><dt>桌面端消息显示名</dt><dd>{{ item.client_nickname || "未设置" }}</dd></div>
              <div><dt>模型</dt><dd>{{ item.selected_model || "未选择" }}</dd></div>
              <div><dt>桌宠回复说话人</dt><dd>{{ item.speaker_name || "AstrBot" }}</dd></div>
              <div><dt>自动开麦</dt><dd>{{ item.auto_start_mic ? "已开启" : "已关闭" }}</dd></div>
              <div><dt>WebSocket</dt><dd>{{ item.host }}:{{ item.websocket_port }}</dd></div>
              <div><dt>HTTP</dt><dd>{{ item.host }}:{{ item.http_port }}</dd></div>
            </dl>
          </article>
        </div>
        <div v-else class="web-control-empty">尚未发现 AG99live 桌宠实例（Adapter）。请先在 AstrBot 中启用插件并配置平台。</div>
        <div class="web-control-footnote">
          <strong>桌面运行状态</strong>
          <p>本页面可配置 AstrBot 插件参数、Live2D Profile、动作样例，以及桌面端的截图、按键说话、模型表现、麦克风、Spout 输出和 ESP32 小屏。PTT 按键绑定与桌面实时动作预览仍由本机运行时处理。</p>
        </div>
      </section>

      <FeaturesPanel
        v-else-if="section === 'features'"
        :platform-id="selectedPlatformId"
        :active="section === 'features'"
        :refresh-key="featureRefreshKey"
        :api-get="apiGet"
        :api-post="apiPost"
        :config-sections="configSections"
        :settings="settings"
        :providers="configProviders"
        :stt-providers="sttProviders"
        :models="modelNameOptions"
        :settings-saving="settingsSaving"
        :settings-dirty="settingsDirty"
        :field-error-path="settingsFieldError"
        :field-error-code="settingsFieldErrorCode"
        :label-for="labelFor"
        :description-for="descriptionFor"
        :message="message"
        @change="applyFieldChange"
        @save-settings="void saveSettings()"
      />

      <section v-else-if="section === 'settings'" class="web-control-content">
        <div class="web-control-section-heading"><div><p>ADAPTER</p><h2>插件运行参数</h2></div></div>
        <SettingsForm
          :sections="systemConfigSections"
          :values="settings"
          :providers="configProviders"
          :stt-providers="sttProviders"
          :models="modelNameOptions"
          :field-error-path="settingsFieldError"
          :field-error-code="settingsFieldErrorCode"
          :disabled="settingsSaving"
          :label-for="labelFor"
          :description-for="descriptionFor"
          :message="message"
          @change="applyFieldChange"
        />
        <DesktopSettingsPanel
          :settings="desktopSettingEntries"
          :connected="desktopSettings.connected"
          :busy="desktopBusy"
          :error="desktopError"
          :on-refresh="refreshDesktopSettings"
          :on-apply="queueDesktopWrite"
        />
        <div class="web-control-form-actions">
          <span class="web-control-form-actions__status">
            {{ settingsDirty ? "有未保存的修改" : "配置已与 AstrBot 同步" }}
          </span>
          <button type="button" :disabled="settingsSaving || !settingsDirty" @click="void saveSettings()">
            {{ settingsSaving ? "保存中…" : "保存设置" }}
          </button>
        </div>
      </section>

      <section v-else-if="section === 'profile'" class="web-control-content">
        <div class="web-control-section-heading">
          <div><p>LIVE2D / CAPABILITIES</p><h2>语义轴 Profile</h2></div>
          <label v-if="modelNameOptions.length" class="web-control-model-picker">
            <span>模型</span>
            <select v-model="selectedModelName">
              <option v-for="name in modelNameOptions" :key="name" :value="name">{{ name }}</option>
            </select>
          </label>
        </div>
        <SemanticAxisProfileEditor
          v-if="profile"
          :current-profile="profile"
          :selected-model-name="selectedModelName"
          :latest-save-result="profileSaveResult"
          @save-semantic-axis-profile="handleSaveProfile"
        />
        <div v-else class="web-control-empty">当前模型没有可编辑的 Semantic Axis Profile。</div>
      </section>

      <section v-else-if="section === 'action-lab'" class="web-control-content">
        <div class="web-control-section-heading"><div><p>MOTION / REFERENCES</p><h2>动作样例与 Prompt 参考</h2></div></div>
        <ArdyMotionPreviewPanel
          :can-preview="motionLabConnected && !!ardyPreviewProfile"
          :pending="motionPreviewPending"
          :status="ardyPreviewStatus"
          @preview="previewArdyMotion"
        />
        <MotionLabActivityPanel
          :events="motionLabEvents"
          :status="motionLabStatus"
          :can-preview="motionLabConnected"
          :preview-pending="motionPreviewPending"
          :preview-status="motionPreviewStatus"
          @preview="previewMotion"
        />
        <ReactionActionCatalogPanel
          enable-preview
          :preview-disabled="!motionLabConnected || !profile || selectedModelName !== activePlatform?.selected_model || motionPreviewPending"
          @preview="previewReaction"
        />
        <section class="web-control-settings-group web-control-action-preferences">
          <header>
            <h2>动作参数过滤</h2>
            <span>LOCAL</span>
          </header>
          <p class="web-control-settings-group__description">
            仅影响此 Web 控制页的参数筛选，不会修改模型 Profile 或桌面运行时。
          </p>
          <label class="web-control-field">
            <span class="web-control-field__label">排除关键词</span>
            <textarea
              v-model="excludedParameterKeywordsText"
              class="web-control-action-preferences__textarea"
              placeholder="hair&#10;bind&#10;physics"
              @change="persistParameterExcludeKeywords"
            />
            <span class="web-control-field__hint">每行一个关键词，也支持逗号分隔；匹配到的参数轴会从实验室筛选结果中隐藏。</span>
          </label>
          <div class="web-control-form-actions">
            <button type="button" class="web-control-refresh" @click="persistParameterExcludeKeywords">应用过滤</button>
            <button type="button" class="web-control-refresh" @click="resetParameterExcludeKeywords">恢复默认</button>
          </div>
        </section>
        <p v-if="motionTuningStatus.rootError || motionTuningStatus.loadError" class="web-control-inline-error">{{ motionTuningStatus.rootError || motionTuningStatus.loadError }}</p>
        <MotionTuningPanel
          :semantic-profile="profile"
          :motion-playback-records="motionPlaybackRecords"
          :motion-tuning-samples="motionTuningSamples"
          :motion-tuning-samples-status="motionTuningStatus"
          :effective-examples="motionTuningStatus.effectiveExamples"
          @request-motion-tuning-samples-sync="void loadSamples()"
          @preview-semantic-motion-intent="previewSemanticMotionIntent"
          @preview-recorded-parameter-plan="previewRecorded"
          @save-motion-tuning-sample="saveSample"
          @delete-motion-tuning-sample="deleteSample"
        />
      </section>

      <section v-else-if="section === 'history'" class="web-control-content">
        <HistoryPanel
          :histories="history.histories.value"
          :messages="history.messages.value"
          :active-history-uid="history.activeHistoryUid.value"
          :viewed-history-uid="history.viewedHistoryUid.value"
          :busy="history.busy.value"
          :available="!!selectedPlatformId"
          :error="history.error.value"
          @refresh="void history.refresh()"
          @view="void history.view($event)"
        />
      </section>
    </section>
  </main>
</template>
