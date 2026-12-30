import { onBeforeUnmount, onMounted, ref } from "vue";

const KEY = "ag99live:pmx-idle";
export const MIN_PMX_IDLE_STRENGTH = 0;
export const MAX_PMX_IDLE_STRENGTH = 2;
export const PMX_IDLE_STRENGTH_STEP = 0.05;

export interface PmxIdlePreferences {
  style: "natural" | "quiet";
  strength: number;
}

export function normalizePmxIdlePreferences(value: unknown): PmxIdlePreferences {
  const raw = value && typeof value === "object"
    ? value as Partial<Record<keyof PmxIdlePreferences, unknown>>
    : {};
  return {
    style: raw.style === "quiet" ? "quiet" : "natural",
    strength: typeof raw.strength === "number" && Number.isFinite(raw.strength)
      ? Math.max(MIN_PMX_IDLE_STRENGTH, Math.min(MAX_PMX_IDLE_STRENGTH, raw.strength))
      : 1,
  };
}

function readPreferences(): PmxIdlePreferences {
  const raw = window.localStorage.getItem(KEY);
  try {
    return normalizePmxIdlePreferences(raw === null ? null : JSON.parse(raw));
  } catch {
    return normalizePmxIdlePreferences(null);
  }
}

export function usePmxIdlePreferences() {
  const preferences = ref(readPreferences());
  function refresh(event: StorageEvent): void {
    if (event.key === KEY || event.key === null) {
      preferences.value = readPreferences();
    }
  }
  function save(): void {
    const oldValue = window.localStorage.getItem(KEY);
    const newValue = JSON.stringify(normalizePmxIdlePreferences(preferences.value));
    if (oldValue === newValue) return;
    window.localStorage.setItem(KEY, newValue);
    window.dispatchEvent(new StorageEvent("storage", {
      key: KEY,
      oldValue,
      newValue,
      storageArea: window.localStorage,
      url: window.location.href,
    }));
  }
  onMounted(() => window.addEventListener("storage", refresh));
  onBeforeUnmount(() => window.removeEventListener("storage", refresh));
  return { preferences, save };
}
