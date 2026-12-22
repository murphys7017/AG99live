import { computed, ref } from "vue";
import {
  CONFIG_ERROR_FALLBACKS,
  isFieldVisible,
  writeField,
  type ConfigField,
  type ConfigSection,
  type ConfigSchemaResponse,
  type ConfigValues,
  type ProviderOption,
} from "./configSchema.js";

interface SettingsApi {
  get: <T>(path: string, params?: Record<string, string | number | boolean>) => Promise<T>;
}

export function useWebControlSettings(api: SettingsApi) {
  const settings = ref<ConfigValues>({});
  const savedSettings = ref<ConfigValues>({});
  const configSections = ref<ConfigSection[]>([]);
  const configDefaults = ref<ConfigValues>({});
  const configProviders = ref<ProviderOption[]>([]);
  const sttProviders = ref<ProviderOption[]>([]);
  const settingsFieldError = ref("");
  const settingsFieldErrorCode = ref("");

  async function loadConfigSchema(isCurrent: () => boolean = () => true): Promise<void> {
    const response = await api.get<ConfigSchemaResponse>("control/config/schema");
    if (!isCurrent()) return;
    configSections.value = response.sections;
    configDefaults.value = response.defaults;
    configProviders.value = response.providers;
    sttProviders.value = response.sttProviders ?? [];
  }

  async function loadSettings(isCurrent: () => boolean = () => true): Promise<void> {
    const response = await api.get<{ settings: ConfigValues }>("control/settings");
    if (!isCurrent()) return;
    const next: ConfigValues = JSON.parse(JSON.stringify(configDefaults.value));
    for (const [section, fields] of Object.entries(response.settings)) {
      next[section] = { ...(next[section] ?? {}), ...fields };
    }
    settings.value = next;
    savedSettings.value = JSON.parse(JSON.stringify(next));
    settingsFieldError.value = "";
    settingsFieldErrorCode.value = "";
  }

  function applyFieldChange(path: string, value: string | number | boolean): void {
    writeField(settings.value, path, value);
    if (settingsFieldError.value) {
      settingsFieldError.value = "";
      settingsFieldErrorCode.value = "";
    }
  }

  const settingsPatch = computed<ConfigValues>(() => {
    const patch: ConfigValues = {};
    for (const section of configSections.value) {
      const current = settings.value[section.key];
      const saved = savedSettings.value[section.key];
      for (const field of section.fields) {
        const value = current?.[field.key];
        if (value !== undefined && value !== saved?.[field.key] && isFieldVisible(field, current)) {
          writeField(patch, `${section.key}.${field.key}`, value);
        }
      }
    }
    return patch;
  });
  const settingsDirty = computed(() => Object.keys(settingsPatch.value).length > 0);

  function message(key: string, fallback: string): string {
    const bridge = window.AstrBotPluginView;
    const short = key.startsWith("errors.") ? key.slice("errors.".length) : key;
    const localized = bridge ? bridge.t(key, "") : "";
    if (localized) return localized;
    return CONFIG_ERROR_FALLBACKS[short] ?? fallback;
  }

  function labelFor(field: ConfigField): string {
    const bridge = window.AstrBotPluginView;
    const localized = bridge ? bridge.t(`views.control-panel.fields.${field.key}`, "") : "";
    return localized || field.label;
  }

  function descriptionFor(field: ConfigField): string {
    const bridge = window.AstrBotPluginView;
    const localized = bridge ? bridge.t(`views.control-panel.fields.${field.key}.hint`, "") : "";
    return localized || field.description;
  }

  return {
    settings,
    savedSettings,
    configSections,
    configDefaults,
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
  };
}
