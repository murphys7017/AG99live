<script setup lang="ts">
import { isFieldVisible } from "./configSchema";
import type {
  ConfigField,
  ConfigSection,
  ConfigValues,
  ProviderOption,
} from "./configSchema";

const SECTION_GROUPS: Record<string, string> = {
  fast_asr: "语音输入",
  general: "基础与会话",
  live2d_input: "模型与输入",
  independent_motion: "动作生成",
  ardy_motion: "动作生成",
  expression_intensity: "动作生成",
  pre_action: "动作生成",
  performance_curve: "动作节奏",
  passive_behavior: "动作生成",
  focus_companion: "工作陪伴",
  weather: "环境感知",
  vad: "语音输入",
  desktop_return: "主动互动",
  desktop_context: "截图",
  desktop_observation: "主动互动",
};

const props = defineProps<{
  sections: ConfigSection[];
  values: ConfigValues;
  providers: ProviderOption[];
  sttProviders: ProviderOption[];
  models: string[];
  fieldErrorPath: string;
  fieldErrorCode: string;
  disabled: boolean;
  labelFor: (field: ConfigField) => string;
  descriptionFor: (field: ConfigField) => string;
  message: (key: string, fallback: string) => string;
  embedded?: boolean;
}>();

const emit = defineEmits<{
  (event: "change", path: string, value: string | number | boolean): void;
}>();

function valueAt(field: ConfigField, sectionKey: string): string | number | boolean {
  const stored = props.values[sectionKey]?.[field.key];
  if (typeof stored === "boolean" || typeof stored === "number" || typeof stored === "string") {
    return stored;
  }
  if (field.kind === "bool") return false;
  if (field.kind === "int" || field.kind === "float") return 0;
  if (field.kind === "choice") return field.default;
  return "";
}

/**
 * Mirrors the backend rules so the user sees the problem before a round trip.
 * The backend stays the authority; this only decides what to mark inline.
 */
function localError(field: ConfigField, sectionKey: string): string {
  const path = `${sectionKey}.${field.key}`;
  if (props.fieldErrorPath === path) {
    return props.message(`errors.${props.fieldErrorCode}`, "");
  }
  const value = valueAt(field, sectionKey);
  if (
    field.kind === "text"
    || field.kind === "secret"
    || field.kind === "model"
    || field.kind === "provider"
  ) {
    const text = String(value).trim();
    const ardyPathRequired = sectionKey === "ardy_motion"
      && props.values.ardy_motion?.enabled === true
      && (field.key === "executable_path" || field.key === "model_dir");
    if ((field.required || ardyPathRequired) && !text) {
      const code = field.key === "executable_path"
        ? "ardy_executable_path_required"
        : field.key === "model_dir"
          ? "ardy_model_dir_required"
          : "settings_value_required";
      return props.message(`errors.${code}`, "");
    }
    if (field.maxLength !== undefined && text.length > field.maxLength) {
      return props.message("errors.settings_value_too_long", "");
    }
    return "";
  }
  if (field.kind === "choice") {
    return field.options?.some((option) => option.value === String(value))
      ? ""
      : props.message("errors.settings_value_invalid", "");
  }
  if (field.kind === "int" || field.kind === "float") {
    const numeric = Number(value);
    if (String(value).trim() === "" || !Number.isFinite(numeric)) {
      return props.message("errors.settings_value_invalid", "");
    }
    if (field.minimum !== undefined && numeric < field.minimum) {
      return props.message("errors.settings_value_out_of_range", "");
    }
    if (field.maximum !== undefined && numeric > field.maximum) {
      return props.message("errors.settings_value_out_of_range", "");
    }
  }
  return "";
}

function visibleFields(section: ConfigSection): ConfigField[] {
  return section.fields.filter((field) => isFieldVisible(field, props.values[section.key]));
}

function providerOptions(field: ConfigField): ProviderOption[] {
  return field.optionsFrom === "sttProviders" ? props.sttProviders : props.providers;
}

function rangeHint(field: ConfigField): string {
  if (field.minimum === undefined || field.maximum === undefined) return "";
  return `${field.minimum} – ${field.maximum}`;
}

function onInput(field: ConfigField, sectionKey: string, event: Event): void {
  const target = event.target as HTMLInputElement | HTMLSelectElement;
  const path = `${sectionKey}.${field.key}`;
  if (field.kind === "bool") {
    emit("change", path, (target as HTMLInputElement).checked);
    return;
  }
  if (field.kind === "int" || field.kind === "float") {
    if (target.value === "") {
      emit("change", path, "");
      return;
    }
    const numeric = Number(target.value);
    emit("change", path, Number.isFinite(numeric) ? numeric : target.value);
    return;
  }
  emit("change", path, target.value);
}
</script>

<template>
  <div class="web-control-settings-grid" :class="{ 'web-control-settings-grid--embedded': embedded }">
    <section
      v-for="section in sections"
      :key="section.key"
      class="web-control-settings-group"
      :class="{ 'web-control-settings-group--embedded': embedded }"
    >
      <header>
        <h2>{{ section.label }}</h2>
        <span>{{ SECTION_GROUPS[section.key] ?? section.key.toUpperCase() }}</span>
      </header>
      <p class="web-control-settings-group__description">{{ section.description }}</p>

      <template v-for="field in visibleFields(section)" :key="field.key">
        <label v-if="field.kind === 'bool'" class="web-control-checkbox">
          <input
            :checked="Boolean(valueAt(field, section.key))"
            type="checkbox"
            :disabled="props.disabled"
            @change="onInput(field, section.key, $event)"
          />
          <span class="web-control-checkbox__copy">
            <strong>{{ labelFor(field) }}</strong>
            <small>{{ descriptionFor(field) }}</small>
          </span>
        </label>

        <label v-else class="web-control-field">
          <span class="web-control-field__label">{{ labelFor(field) }}</span>

          <textarea
            v-if="field.kind === 'json'"
            :value="String(valueAt(field, section.key))"
            :maxlength="field.maxLength"
            :disabled="props.disabled"
            rows="6"
            @input="onInput(field, section.key, $event)"
          />

          <textarea
            v-else-if="field.kind === 'secret' && field.multiline"
            :value="String(valueAt(field, section.key))"
            :maxlength="field.maxLength"
            :disabled="props.disabled"
            class="web-control-secret-multiline"
            rows="4"
            spellcheck="false"
            autocomplete="new-password"
            @input="onInput(field, section.key, $event)"
          />

          <input
            v-else-if="field.kind === 'secret'"
            :value="String(valueAt(field, section.key))"
            type="password"
            :maxlength="field.maxLength"
            :disabled="props.disabled"
            autocomplete="new-password"
            @input="onInput(field, section.key, $event)"
          />

          <input
            v-else-if="field.kind === 'text'"
            :value="String(valueAt(field, section.key))"
            type="text"
            :maxlength="field.maxLength"
            :disabled="props.disabled"
            @input="onInput(field, section.key, $event)"
          />

          <input
            v-else-if="field.kind === 'int' || field.kind === 'float'"
            :value="valueAt(field, section.key)"
            type="number"
            :min="field.minimum"
            :max="field.maximum"
            :step="field.step ?? (field.kind === 'int' ? 1 : 0.01)"
            :disabled="props.disabled"
            @input="onInput(field, section.key, $event)"
          />

          <select
            v-else-if="field.kind === 'choice'"
            :value="String(valueAt(field, section.key))"
            :disabled="props.disabled"
            @change="onInput(field, section.key, $event)"
          >
            <option v-for="option in field.options ?? []" :key="option.value" :value="option.value">
              {{ option.label }}
            </option>
          </select>

          <select
            v-else-if="field.kind === 'model'"
            :value="String(valueAt(field, section.key))"
            :disabled="props.disabled"
            @change="onInput(field, section.key, $event)"
          >
            <option value="">自动选择</option>
            <option v-for="name in models" :key="name" :value="name">{{ name }}</option>
          </select>

          <select
            v-else-if="field.kind === 'provider'"
            :value="String(valueAt(field, section.key))"
            :disabled="props.disabled"
            @change="onInput(field, section.key, $event)"
          >
            <option value="">
              {{ field.optionsFrom === "sttProviders" && !sttProviders.length ? "AstrBot 中暂无语音识别模型" : "未选择" }}
            </option>
            <option
              v-if="valueAt(field, section.key) && !providerOptions(field).some((option) => option.id === valueAt(field, section.key))"
              :value="valueAt(field, section.key)"
              disabled
            >
              {{ valueAt(field, section.key) }}（不可用）
            </option>
            <option v-for="option in providerOptions(field)" :key="option.id" :value="option.id">
              {{ option.id }}<template v-if="option.model"> — {{ option.model }}</template>
            </option>
          </select>

          <span v-if="rangeHint(field)" class="web-control-field__hint">允许范围 {{ rangeHint(field) }}</span>
          <span class="web-control-field__hint">{{ descriptionFor(field) }}</span>
          <span v-if="localError(field, section.key)" class="web-control-field__error" role="alert">
            {{ localError(field, section.key) }}
          </span>
        </label>
      </template>
    </section>
  </div>
</template>
