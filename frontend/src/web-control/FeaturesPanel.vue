<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import ReadingPanel from "./ReadingPanel.vue";
import SchedulePanel from "./SchedulePanel.vue";
import SettingsForm from "./SettingsForm.vue";
import type {
  ConfigSection,
  ConfigValues,
  ProviderOption,
} from "./configSchema";
import { writeField } from "./configSchema";

type FeatureCommand = {
  id: string;
  label: string;
  description: string;
};

type FeatureStatus = {
  phase: string;
  enabled: boolean;
  available: boolean;
  message: string;
  attributions?: string[];
};

type FeatureInfo = {
  id: string;
  label: string;
  description: string;
  config_section: string | null;
  commands: FeatureCommand[];
  status: FeatureStatus;
};

type FeatureSettingsResponse = {
  platform_id?: string;
  sections?: ConfigSection[];
  settings?: ConfigValues;
};

type FeatureSettingsSaveResponse = FeatureSettingsResponse & {
  ok?: boolean;
  error?: { code?: string; field?: string };
};

type FeatureResultRecord = {
  result_id: string;
  feature_id: string;
  platform_id: string;
  purpose: string;
  submitted_at_epoch_ms: number;
  finished_at_epoch_ms: number;
  status: string;
  accepted: boolean;
  reason: string | null;
  turn_id: string | null;
  delivery_turn_id: string | null;
  text_preview: string;
};

const props = defineProps<{
  platformId: string;
  active: boolean;
  refreshKey: number;
  apiGet: (path: string, params?: Record<string, string | number | boolean>) => Promise<unknown>;
  apiPost: (path: string, body: unknown) => Promise<unknown>;
  configSections: ConfigSection[];
  settings: ConfigValues;
  providers: ProviderOption[];
  sttProviders: ProviderOption[];
  models: string[];
  settingsSaving: boolean;
  settingsDirty: boolean;
  fieldErrorPath: string;
  fieldErrorCode: string;
  labelFor: (field: ConfigSection["fields"][number]) => string;
  descriptionFor: (field: ConfigSection["fields"][number]) => string;
  message: (key: string, fallback: string) => string;
}>();

const emit = defineEmits<{
  change: [path: string, value: string | number | boolean];
  saveSettings: [];
}>();

const features = ref<FeatureInfo[]>([]);
const recentResults = ref<FeatureResultRecord[]>([]);
const loading = ref(false);
const error = ref("");
const notice = ref("");
const resultsError = ref("");
const pendingCommand = ref("");
const testPending = ref(false);
const featureConfigSections = ref<ConfigSection[]>([]);
const featureSettings = ref<ConfigValues>({});
const featureSavedSettings = ref<ConfigValues>({});
const featureSettingsSaving = ref(false);
const featureFieldError = ref("");
const featureFieldErrorCode = ref("");
let revision = 0;
let resultsRevision = 0;
let commandRevision = 0;

const PLATFORM_SCOPED_CONFIG_SECTIONS = new Set([
  "focus_companion",
  "media_companion",
  "weather",
]);

function phaseLabel(phase: string): string {
  return ({
    active: "运行中",
    break_due: "建议休息",
    blocked: "请求已暂停",
    busy: "暂不可触发",
    cooldown: "冷却中",
    day: "白天",
    disabled: "已关闭",
    failed: "启动失败",
    faulted: "异常暂停",
    finished: "已结束",
    ready: "可用",
    registered: "等待启动",
    running: "运行中",
    stopped: "已停止",
    playing: "播放中",
    unknown: "未知",
    unavailable: "不可用",
    waiting: "等待连接",
    night: "夜晚",
    focusing: "专注中",
    idle: "未开始",
    paused: "已暂停",
    resting: "休息中",
    stale: "数据过期",
  } as Record<string, string>)[phase] ?? phase;
}

function resultStatusLabel(status: string): string {
  return ({
    queued: "已排队",
    played: "已完成",
    silent: "未表达",
    suppressed: "已抑制",
    busy: "当前忙碌",
    rejected: "未接纳",
    failed: "失败",
    unknown: "结果未知",
  } as Record<string, string>)[status] ?? status;
}

function resultTime(timestamp: number): string {
  const date = new Date(timestamp);
  return Number.isFinite(date.getTime())
    ? date.toLocaleTimeString(undefined, {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    })
    : "时间未知";
}

function featureLabel(featureId: string): string {
  return features.value.find((feature) => feature.id === featureId)?.label ?? featureId;
}

async function loadRecentResults(platformId: string): Promise<void> {
  const currentRevision = ++resultsRevision;
  try {
    const response = await props.apiGet("control/features/results", {
      platform_id: platformId,
      limit: 20,
    }) as { platform_id?: string; items?: FeatureResultRecord[] };
    if (
      currentRevision !== resultsRevision
      || props.platformId !== platformId
      || response.platform_id !== platformId
      || !Array.isArray(response.items)
    ) {
      return;
    }
    recentResults.value = response.items;
    resultsError.value = "";
  } catch {
    if (currentRevision === resultsRevision && props.platformId === platformId) {
      resultsError.value = "最近活动暂时无法读取。";
    }
  }
}

function commandAvailable(feature: FeatureInfo, command: FeatureCommand): boolean {
  const phase = feature.status.phase;
  if (feature.id === "weather" && command.id === "refresh") {
    return feature.status.enabled && !["disabled", "blocked"].includes(phase);
  }
  if (command.id === "end") {
    return ["focusing", "paused", "resting", "break_due"].includes(phase);
  }
  if (!feature.status.available) return false;
  if (command.id === "start") return phase === "idle";
  if (command.id === "pause") return phase === "focusing";
  if (command.id === "resume") return phase === "paused";
  if (command.id === "start_break") return phase === "focusing" || phase === "break_due";
  if (command.id === "finish_break") return phase === "resting";
  if (command.id === "skip_break") return phase === "break_due";
  return true;
}

function configSection(feature: FeatureInfo): ConfigSection | undefined {
  if (!feature.config_section) return undefined;
  const sections = PLATFORM_SCOPED_CONFIG_SECTIONS.has(feature.config_section)
    ? featureConfigSections.value
    : props.configSections;
  return sections.find((section) => section.key === feature.config_section);
}

function isPlatformScoped(feature: FeatureInfo): boolean {
  return Boolean(feature.config_section && PLATFORM_SCOPED_CONFIG_SECTIONS.has(feature.config_section));
}

function featureValues(feature: FeatureInfo): ConfigValues {
  return isPlatformScoped(feature) ? featureSettings.value : props.settings;
}

function featureSettingsDirty(): boolean {
  const patch: ConfigValues = {};
  for (const section of featureConfigSections.value) {
    const current = featureSettings.value[section.key];
    const saved = featureSavedSettings.value[section.key];
    for (const field of section.fields) {
      const value = current?.[field.key];
      if (value !== undefined && value !== saved?.[field.key]) {
        writeField(patch, `${section.key}.${field.key}`, value);
      }
    }
  }
  return Object.keys(patch).length > 0;
}

const featureSettingsDirtyValue = computed(featureSettingsDirty);

function forwardChange(
  feature: FeatureInfo,
  path: string,
  value: string | number | boolean,
): void {
  if (!isPlatformScoped(feature)) {
    emit("change", path, value);
    return;
  }
  writeField(featureSettings.value, path, value);
  featureFieldError.value = "";
  featureFieldErrorCode.value = "";
}

function featureSettingsPatch(): ConfigValues {
  const patch: ConfigValues = {};
  for (const section of featureConfigSections.value) {
    const current = featureSettings.value[section.key];
    const saved = featureSavedSettings.value[section.key];
    for (const field of section.fields) {
      const value = current?.[field.key];
      if (value !== undefined && value !== saved?.[field.key]) {
        writeField(patch, `${section.key}.${field.key}`, value);
      }
    }
  }
  return patch;
}

async function saveFeatureSettings(): Promise<void> {
  const platformId = props.platformId;
  const patch = featureSettingsPatch();
  if (!platformId || !Object.keys(patch).length || featureSettingsSaving.value) return;
  featureSettingsSaving.value = true;
  error.value = "";
  notice.value = "";
  try {
    const response = await props.apiPost("control/features/settings", {
      platform_id: platformId,
      settings: patch,
    }) as FeatureSettingsSaveResponse;
    if (response.ok !== true || !response.settings) {
      featureFieldError.value = response.error?.field ?? "";
      featureFieldErrorCode.value = response.error?.code ?? "feature_settings_save_failed";
      error.value = "陪伴功能配置未保存。";
      return;
    }
    featureConfigSections.value = response.sections ?? featureConfigSections.value;
    featureSettings.value = JSON.parse(JSON.stringify(response.settings));
    featureSavedSettings.value = JSON.parse(JSON.stringify(response.settings));
    notice.value = "陪伴功能配置已保存。";
    await load();
  } catch (cause) {
    error.value = featureErrorMessage(cause);
  } finally {
    featureSettingsSaving.value = false;
  }
}

async function testProactiveMessage(): Promise<void> {
  const platformId = props.platformId;
  if (testPending.value || !platformId) return;
  const currentCommand = ++commandRevision;
  testPending.value = true;
  error.value = "";
  notice.value = "";
  try {
    const response = await props.apiPost("control/features/test-message", {
      platform_id: platformId,
    }) as { result?: { accepted?: boolean } };
    if (currentCommand !== commandRevision || props.platformId !== platformId) return;
    if (response.result?.accepted !== true) {
      error.value = "测试消息未进入队列，请检查桌面端连接或当前对话状态。";
      return;
    }
    notice.value = "主动对话测试消息已进入队列。";
  } catch (cause) {
    if (currentCommand === commandRevision && props.platformId === platformId) {
      error.value = featureErrorMessage(cause);
    }
  } finally {
    if (currentCommand === commandRevision) testPending.value = false;
  }
}

function featureErrorMessage(cause: unknown): string {
  const code = cause instanceof Error ? cause.message : String(cause);
  if (code.startsWith("weather_configuration_invalid:")) {
    return "天气配置不完整，请检查天气设置。";
  }
  const messages: Record<string, string> = {
    weather_refresh_failed: "天气刷新失败，仍保留最近一次有效数据。",
    weather_refresh_too_soon: "手动刷新间隔至少为 60 秒。",
    weather_refresh_blocked: "天气请求已暂停，请先修正凭据或等待限流冷却结束。",
    feature_message_not_accepted: "主动消息未进入队列，请检查桌面端连接或当前对话状态。",
    queue_unavailable: "主动消息未进入队列，请检查桌面端连接或当前对话状态。",
    muted: "主动对话已静默，请先对桌宠说“可以说话了”。",
    duplicate: "刚刚已提交相同消息，请稍后再试。",
    feature_unavailable: "陪伴功能运行时尚未启动。",
  };
  return messages[code] ?? code;
}

function attributionHref(value: string): string {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : "";
  } catch {
    return "";
  }
}

async function load(): Promise<void> {
  const currentRevision = ++revision;
  const platformId = props.platformId;
  if (!props.active || !platformId || document.hidden) {
    if (!props.active || !platformId) {
      features.value = [];
      recentResults.value = [];
      resultsError.value = "";
      resultsRevision += 1;
    }
    error.value = "";
    loading.value = false;
    return;
  }
  void loadRecentResults(platformId);
  loading.value = true;
  error.value = "";
  try {
    const [response, settingsResponse] = await Promise.all([
      props.apiGet("control/features", { platform_id: platformId }),
      props.apiGet("control/features/settings", { platform_id: platformId }),
    ]) as [{ platform_id?: string; features?: FeatureInfo[] }, FeatureSettingsResponse];
    if (
      currentRevision !== revision
      || props.platformId !== platformId
      || response.platform_id !== platformId
      || !Array.isArray(response.features)
    ) {
      return;
    }
    features.value = response.features;
    if (
      settingsResponse.platform_id === platformId
      && Array.isArray(settingsResponse.sections)
      && settingsResponse.settings
    ) {
      featureConfigSections.value = settingsResponse.sections;
      featureSettings.value = JSON.parse(JSON.stringify(settingsResponse.settings));
      featureSavedSettings.value = JSON.parse(JSON.stringify(settingsResponse.settings));
      featureFieldError.value = "";
      featureFieldErrorCode.value = "";
    }
  } catch (cause) {
    if (currentRevision === revision) {
      error.value = cause instanceof Error ? cause.message : String(cause);
    }
  } finally {
    if (currentRevision === revision) loading.value = false;
  }
}

async function execute(feature: FeatureInfo, command: FeatureCommand): Promise<void> {
  const platformId = props.platformId;
  if (pendingCommand.value || !platformId) return;
  const currentCommand = ++commandRevision;
  pendingCommand.value = `${feature.id}:${command.id}`;
  error.value = "";
  notice.value = "";
  try {
    const response = await props.apiPost("control/features/command", {
      platform_id: platformId,
      feature_id: feature.id,
      command_id: command.id,
      arguments: {},
    }) as { result?: { accepted?: boolean } };
    if (currentCommand !== commandRevision || props.platformId !== platformId) return;
    if (response.result?.accepted === false) {
      error.value = "命令未受理，功能状态可能已变化，请刷新后重试。";
      await load();
      return;
    }
    notice.value = `${feature.label}：${command.label}已提交。`;
    await load();
  } catch (cause) {
    if (currentCommand === commandRevision && props.platformId === platformId) {
      error.value = featureErrorMessage(cause);
    }
  } finally {
    if (currentCommand === commandRevision) pendingCommand.value = "";
  }
}

watch(
  () => [props.active, props.platformId, props.refreshKey] as const,
  (current, previous) => {
    if (previous && current[1] !== previous[1]) {
      features.value = [];
      recentResults.value = [];
      resultsError.value = "";
      error.value = "";
      notice.value = "";
      pendingCommand.value = "";
      commandRevision += 1;
    }
    void load();
  },
  { immediate: true },
);

let refreshTimer: ReturnType<typeof setInterval> | undefined;

function stopRefreshTimer(): void {
  if (refreshTimer !== undefined) clearInterval(refreshTimer);
  refreshTimer = undefined;
}

function syncRefreshTimer(): void {
  stopRefreshTimer();
  if (!props.active || !props.platformId || document.hidden) return;
  refreshTimer = setInterval(() => {
    if (!loading.value && !pendingCommand.value) void load();
  }, 5000);
}

watch(
  () => props.active && Boolean(props.platformId),
  syncRefreshTimer,
  { immediate: true },
);

function onVisibilityChange(): void {
  if (document.hidden) {
    stopRefreshTimer();
    revision += 1;
    resultsRevision += 1;
    loading.value = false;
    return;
  }
  if (props.active) void load();
  syncRefreshTimer();
}

document.addEventListener("visibilitychange", onVisibilityChange);

onBeforeUnmount(() => {
  stopRefreshTimer();
  document.removeEventListener("visibilitychange", onVisibilityChange);
  revision += 1;
  resultsRevision += 1;
});
</script>

<template>
  <section class="web-control-content">
    <div class="web-control-section-heading">
      <div><p>FEATURE RUNTIME</p><h2>陪伴功能</h2></div>
      <div class="web-control-feature-tools">
        <button type="button" :disabled="loading || !platformId" @click="void load()">
          {{ loading ? "刷新中…" : "刷新状态" }}
        </button>
        <button
          type="button"
          :disabled="testPending || !platformId"
          @click="void testProactiveMessage()"
        >
          {{ testPending ? "提交中…" : "测试主动对话" }}
        </button>
      </div>
    </div>

    <div v-if="error" class="web-control-message web-control-message--error" role="alert">
      {{ error }}
    </div>
    <div v-else-if="notice" class="web-control-message" role="status">
      {{ notice }}
    </div>

    <details class="web-control-feature-activity">
      <summary>最近活动 <span>{{ recentResults.length }}</span></summary>
      <p v-if="resultsError" class="web-control-feature-activity__empty" role="status">
        {{ resultsError }}
      </p>
      <div v-else-if="recentResults.length" class="web-control-feature-activity__list">
        <article v-for="result in recentResults" :key="result.result_id">
          <div class="web-control-feature-activity__heading">
            <strong>{{ featureLabel(result.feature_id) }}</strong>
            <span :data-status="result.status">{{ resultStatusLabel(result.status) }}</span>
            <time>{{ resultTime(result.submitted_at_epoch_ms) }}</time>
          </div>
          <p>{{ result.purpose }}</p>
          <p v-if="result.reason" class="web-control-feature-activity__reason">{{ result.reason }}</p>
          <p v-if="result.text_preview" class="web-control-feature-activity__preview">
            {{ result.text_preview }}
          </p>
          <small v-if="result.turn_id">
            Turn {{ result.delivery_turn_id || result.turn_id }}
          </small>
        </article>
      </div>
      <p v-else class="web-control-feature-activity__empty">暂无最近活动。</p>
    </details>

    <div v-if="features.length" class="web-control-feature-list">
      <article v-for="feature in features" :key="feature.id" class="web-control-feature">
        <header>
          <div>
            <h3>{{ feature.label }}</h3>
            <p>{{ feature.description }}</p>
          </div>
          <span
            class="web-control-feature__phase"
            :data-phase="feature.status.phase"
          >
            {{ phaseLabel(feature.status.phase) }}
          </span>
        </header>
        <p class="web-control-feature__status">{{ feature.status.message }}</p>
        <p
          v-if="feature.id === 'weather' && feature.status.available"
          class="web-control-feature__attribution"
        >
          Weather service by
          <a href="https://www.qweather.com/" target="_blank" rel="noreferrer">QWeather</a>
          <template
            v-for="(attribution, index) in feature.status.attributions ?? []"
            :key="`${feature.id}:attribution:${index}`"
          >
            ·
            <a
              v-if="attributionHref(attribution)"
              :href="attributionHref(attribution)"
              target="_blank"
              rel="noreferrer"
            >{{ attribution }}</a>
            <span v-else>{{ attribution }}</span>
          </template>
        </p>
        <ReadingPanel v-if="feature.id === 'text_co_reading'" :key="platformId" :platform-id="platformId" />
        <footer v-else>
          <button
            v-for="command in feature.commands"
            :key="command.id"
            type="button"
            :disabled="Boolean(pendingCommand) || !commandAvailable(feature, command)"
            :title="command.description"
            @click="void execute(feature, command)"
          >
            {{ pendingCommand === `${feature.id}:${command.id}` ? "处理中…" : command.label }}
          </button>
        </footer>
        <SchedulePanel
          v-if="feature.id === 'schedule'"
          :platform-id="platformId"
          :active="active"
          :refresh-key="refreshKey"
          :api-get="apiGet"
          :api-post="apiPost"
        />
        <details v-if="configSection(feature)" class="web-control-feature__settings">
          <summary>配置</summary>
          <SettingsForm
            :sections="[configSection(feature)!]"
            :values="featureValues(feature)"
            :providers="providers"
            :stt-providers="sttProviders"
            :models="models"
            :field-error-path="isPlatformScoped(feature) ? featureFieldError : fieldErrorPath"
            :field-error-code="isPlatformScoped(feature) ? featureFieldErrorCode : fieldErrorCode"
            :disabled="isPlatformScoped(feature) ? featureSettingsSaving : settingsSaving"
            :label-for="labelFor"
            :description-for="descriptionFor"
            :message="message"
            embedded
            @change="(path, value) => forwardChange(feature, path, value)"
          />
          <div class="web-control-feature__settings-actions">
            <span>
              {{
                isPlatformScoped(feature)
                  ? (featureSettingsDirtyValue ? "有未保存的修改" : "配置已保存")
                  : (settingsDirty ? "有未保存的修改" : "配置已保存")
              }}
            </span>
            <button
              type="button"
              :disabled="isPlatformScoped(feature)
                ? featureSettingsSaving || !featureSettingsDirtyValue
                : settingsSaving || !settingsDirty"
              @click="isPlatformScoped(feature) ? void saveFeatureSettings() : emit('saveSettings')"
            >
              {{
                isPlatformScoped(feature)
                  ? (featureSettingsSaving ? "保存中…" : "保存配置")
                  : (settingsSaving ? "保存中…" : "保存配置")
              }}
            </button>
          </div>
        </details>
      </article>
    </div>
    <div v-else-if="!loading" class="web-control-empty">
      当前没有已注册的陪伴功能。
    </div>
  </section>
</template>
