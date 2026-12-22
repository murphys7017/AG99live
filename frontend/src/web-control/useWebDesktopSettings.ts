import { computed, onBeforeUnmount, onMounted, ref, watch, type Ref } from "vue";
import {
  desktopErrorMessage,
  type DesktopSettingsQueryResponse,
  type DesktopSettingsState,
} from "./desktopSettings.js";

interface DesktopSettingsApi {
  get: <T>(path: string, params?: Record<string, string | number | boolean>) => Promise<T>;
  post: <T>(path: string, body: unknown) => Promise<T>;
}

const DESKTOP_STATE_POLL_MS = 8000;

export function useWebDesktopSettings(
  selectedPlatformId: Readonly<Ref<string>>,
  section: Readonly<Ref<string>>,
  api: DesktopSettingsApi,
) {
  const desktopSettings = ref<DesktopSettingsState>({
    connected: false,
    connectionRevision: 0,
    platformId: "",
    settings: {},
  });
  const desktopBusyCount = ref(0);
  const desktopBusy = computed(() => desktopBusyCount.value > 0);
  const desktopError = ref("");
  const desktopRefreshes = new Map<string, Promise<void>>();
  const desktopWriteQueues = new Map<string, Promise<void>>();
  let desktopPollTimer: ReturnType<typeof setInterval> | null = null;

  const desktopSettingEntries = computed(() =>
    Object.values(desktopSettings.value.settings).sort((left, right) => left.order - right.order),
  );

  async function loadDesktopSettings(): Promise<void> {
    desktopError.value = "";
    if (!selectedPlatformId.value) {
      desktopSettings.value = {
        connected: false,
        connectionRevision: 0,
        platformId: "",
        settings: {},
      };
      return;
    }
    const platformId = selectedPlatformId.value;
    try {
      const next = await api.get<DesktopSettingsState>("control/desktop/settings", {
        platform_id: platformId,
      });
      if (selectedPlatformId.value !== platformId) return;
      const current = desktopSettings.value;
      const samePlatform = current.platformId === platformId;
      const useObservedConnection = !samePlatform
        || next.connectionRevision >= current.connectionRevision;
      desktopSettings.value = {
        connected: useObservedConnection ? next.connected : current.connected,
        connectionRevision: samePlatform
          ? Math.max(current.connectionRevision, next.connectionRevision)
          : next.connectionRevision,
        platformId,
        settings: mergeDesktopSettings(next.settings, platformId),
      };
    } catch (error) {
      if (selectedPlatformId.value === platformId) {
        desktopError.value = desktopErrorMessage(error instanceof Error ? error.message : "");
      }
    }
  }

  async function listDesktopSettings(platformId = selectedPlatformId.value): Promise<void> {
    if (!platformId || selectedPlatformId.value !== platformId) return;
    const currentRequest = desktopRefreshes.get(platformId);
    if (currentRequest) return currentRequest;

    const request = (async () => {
      try {
        const next = await api.post<DesktopSettingsState>("control/desktop/settings/list", {
          platform_id: platformId,
        });
        if (selectedPlatformId.value !== platformId) return;
        const current = desktopSettings.value;
        const samePlatform = current.platformId === platformId;
        const useObservedConnection = !samePlatform
          || next.connectionRevision >= current.connectionRevision;
        desktopSettings.value = {
          connected: useObservedConnection ? next.connected : current.connected,
          connectionRevision: samePlatform
            ? Math.max(current.connectionRevision, next.connectionRevision)
            : next.connectionRevision,
          platformId,
          settings: mergeDesktopSettings(next.settings, platformId),
        };
      } catch (error) {
        if (selectedPlatformId.value === platformId) {
          desktopError.value = desktopErrorMessage(error instanceof Error ? error.message : "");
        }
      }
    })();
    desktopRefreshes.set(platformId, request);
    try {
      await request;
    } finally {
      if (desktopRefreshes.get(platformId) === request) desktopRefreshes.delete(platformId);
    }
  }

  async function queryDesktopSetting(
    key: string,
    action: "list" | "set",
    value?: string,
    platformId = selectedPlatformId.value,
  ): Promise<void> {
    if (!platformId) return;
    desktopBusyCount.value += 1;
    if (selectedPlatformId.value === platformId) desktopError.value = "";
    let rejectedError = "";
    let relatedKey = "";
    try {
      const response = await api.post<DesktopSettingsQueryResponse>(
        "control/desktop/settings",
        { platform_id: platformId, key, action, value },
      );
      if (selectedPlatformId.value !== platformId) return;
      const current = desktopSettings.value;
      const samePlatform = current.platformId === platformId;
      const useObservedConnection = !samePlatform
        || response.connectionRevision >= current.connectionRevision;
      desktopSettings.value = {
        connected: useObservedConnection ? response.connected : current.connected,
        connectionRevision: samePlatform
          ? Math.max(current.connectionRevision, response.connectionRevision)
          : response.connectionRevision,
        platformId,
        settings: mergeDesktopSettings(
          response.key && response.settings?.[response.key]
            ? { [response.key]: response.settings[response.key] }
            : response.settings ?? desktopSettings.value.settings,
        ),
      };
      if (!response.ok) {
        rejectedError = desktopErrorMessage(response.error?.code);
        desktopError.value = rejectedError;
      } else if (action === "set") {
        relatedKey = relatedDesktopSettingKey(key);
      }
    } catch (error) {
      if (selectedPlatformId.value === platformId) {
        desktopError.value = error instanceof Error ? error.message : String(error);
      }
    } finally {
      desktopBusyCount.value -= 1;
    }
    if (rejectedError && action === "set" && selectedPlatformId.value === platformId) {
      await refreshDesktopSettings(platformId);
      desktopError.value = rejectedError;
    } else if (relatedKey && selectedPlatformId.value === platformId) {
      await queryDesktopSettingForPlatform(relatedKey, "list", platformId);
    }
  }

  function relatedDesktopSettingKey(key: string): string {
    switch (key) {
      case "esp32_display_crop_x": return "esp32_display_crop_w";
      case "esp32_display_crop_y": return "esp32_display_crop_h";
      case "esp32_display_crop_w": return "esp32_display_crop_x";
      case "esp32_display_crop_h": return "esp32_display_crop_y";
      default: return "";
    }
  }

  function queueDesktopWrite(key: string, value: string): void {
    const platformId = selectedPlatformId.value;
    if (!platformId) return;
    const queueKey = JSON.stringify([platformId, key]);
    const previous = desktopWriteQueues.get(queueKey) ?? Promise.resolve();
    const next = previous
      .catch(() => undefined)
      .then(() => queryDesktopSetting(key, "set", value, platformId))
      .finally(() => {
        if (desktopWriteQueues.get(queueKey) === next) desktopWriteQueues.delete(queueKey);
      });
    desktopWriteQueues.set(queueKey, next);
  }

  async function refreshDesktopSettings(platformId = selectedPlatformId.value): Promise<void> {
    if (!platformId || selectedPlatformId.value !== platformId) return;
    await listDesktopSettings(platformId);
  }

  async function queryDesktopSettingForPlatform(
    key: string,
    action: "list" | "set",
    platformId: string,
    value?: string,
  ): Promise<void> {
    if (selectedPlatformId.value !== platformId) return;
    await queryDesktopSetting(key, action, value, platformId);
  }

  function mergeDesktopSettings(
    nextSettings: DesktopSettingsState["settings"],
    platformId = selectedPlatformId.value,
  ): DesktopSettingsState["settings"] {
    if (desktopSettings.value.platformId !== platformId) return { ...nextSettings };
    const merged = { ...desktopSettings.value.settings };
    for (const [key, next] of Object.entries(nextSettings)) {
      const current = merged[key];
      const nextTime = Date.parse(next.reportedAt);
      const currentTime = current ? Date.parse(current.reportedAt) : Number.NaN;
      if (
        !current
        || (Number.isFinite(nextTime)
          && (!Number.isFinite(currentTime) || nextTime >= currentTime))
      ) {
        merged[key] = next;
      }
    }
    return merged;
  }

  function stopDesktopPolling(): void {
    if (desktopPollTimer !== null) {
      clearInterval(desktopPollTimer);
      desktopPollTimer = null;
    }
  }

  function startDesktopPolling(): void {
    stopDesktopPolling();
    if (section.value !== "settings" || document.hidden || desktopBusy.value) return;
    desktopPollTimer = setInterval(() => {
      if (!document.hidden && !desktopBusy.value) void loadDesktopSettings();
    }, DESKTOP_STATE_POLL_MS);
  }

  function onVisibilityChange(): void {
    if (document.hidden) {
      stopDesktopPolling();
      return;
    }
    if (section.value === "settings") {
      void loadDesktopSettings();
      startDesktopPolling();
    }
  }

  watch(section, () => {
    if (section.value === "settings") void loadDesktopSettings();
    startDesktopPolling();
  });
  onMounted(() => document.addEventListener("visibilitychange", onVisibilityChange));
  onBeforeUnmount(() => {
    stopDesktopPolling();
    document.removeEventListener("visibilitychange", onVisibilityChange);
  });

  return {
    desktopSettings,
    desktopSettingEntries,
    desktopBusy,
    desktopError,
    loadDesktopSettings,
    refreshDesktopSettings,
    queueDesktopWrite,
  };
}
