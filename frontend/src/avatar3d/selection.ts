import { onBeforeUnmount, onMounted, reactive, toRefs } from "vue";

export type AvatarKind = "live2d" | "pmx";

export interface AvatarSelection {
  kind: AvatarKind;
  pmxModelPath: string;
}

export const AVATAR_SELECTION_KEY = "ag99live:avatar-selection";
export const DEFAULT_PMX_MODEL_PATH =
  "/pmx_models/姬辰星-云篆/姬辰星-云篆.pmx";
export const DEFAULT_PMX_PROFILE_REVISION = 2;

const DEFAULT_SELECTION: AvatarSelection = {
  kind: "live2d",
  pmxModelPath: DEFAULT_PMX_MODEL_PATH,
};

function notifySelectionChanged(oldValue: string | null, newValue: string): void {
  window.dispatchEvent(new StorageEvent("storage", {
    key: AVATAR_SELECTION_KEY,
    oldValue,
    newValue,
    storageArea: window.localStorage,
    url: window.location.href,
  }));
}

function isAvatarKind(value: unknown): value is AvatarKind {
  return value === "live2d" || value === "pmx";
}

function normalizeSelection(value: unknown): AvatarSelection {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return { ...DEFAULT_SELECTION };
  }

  const record = value as Record<string, unknown>;
  return {
    kind: isAvatarKind(record.kind) ? record.kind : DEFAULT_SELECTION.kind,
    pmxModelPath: typeof record.pmxModelPath === "string"
      && record.pmxModelPath.trim()
      ? record.pmxModelPath.trim()
      : DEFAULT_SELECTION.pmxModelPath,
  };
}

export function loadAvatarSelection(): AvatarSelection {
  if (typeof window === "undefined") {
    return { ...DEFAULT_SELECTION };
  }

  const raw = window.localStorage.getItem(AVATAR_SELECTION_KEY);
  if (!raw) {
    return { ...DEFAULT_SELECTION };
  }

  try {
    return normalizeSelection(JSON.parse(raw));
  } catch {
    window.localStorage.removeItem(AVATAR_SELECTION_KEY);
    return { ...DEFAULT_SELECTION };
  }
}

export function saveAvatarSelection(selection: AvatarSelection): void {
  const normalized = normalizeSelection(selection);
  const nextValue = JSON.stringify(normalized);
  const oldValue = window.localStorage.getItem(AVATAR_SELECTION_KEY);
  window.localStorage.setItem(AVATAR_SELECTION_KEY, nextValue);
  if (oldValue !== nextValue) {
    notifySelectionChanged(oldValue, nextValue);
  }
}

export function resolvePmxModelUrl(modelPath: string, httpBaseUrl: string): string {
  const trimmedPath = modelPath.trim();
  if (!trimmedPath) {
    throw new Error("PMX 模型路径不能为空。");
  }

  try {
    const explicitUrl = new URL(trimmedPath);
    if (explicitUrl.protocol !== "http:" && explicitUrl.protocol !== "https:") {
      throw new Error("PMX 模型地址必须使用 HTTP(S)。");
    }
    return encodeURI(explicitUrl.toString());
  } catch (error) {
    if (error instanceof Error && error.message.includes("必须使用 HTTP(S)")) {
      throw error;
    }
  }

  const baseUrl = httpBaseUrl.trim();
  if (!baseUrl) {
    throw new Error("等待适配器下发静态资源地址。");
  }

  try {
    const normalizedBase = baseUrl.endsWith("/") ? baseUrl : `${baseUrl}/`;
    return encodeURI(new URL(trimmedPath.replace(/\\/g, "/"), normalizedBase).toString());
  } catch {
    throw new Error("PMX 模型路径无效。");
  }
}

export function inferPmxModelId(modelPath: string): string {
  const normalized = modelPath.replace(/\\/g, "/");
  const fileName = normalized.split("/").pop() ?? "pmx_model";
  return fileName.replace(/\.pmx$/i, "") || "pmx_model";
}

export function useAvatarSelection() {
  const selection = reactive(loadAvatarSelection());

  function apply(next: AvatarSelection): void {
    const normalized = normalizeSelection(next);
    selection.kind = normalized.kind;
    selection.pmxModelPath = normalized.pmxModelPath;
  }

  function onStorage(event: StorageEvent): void {
    if (event.key !== AVATAR_SELECTION_KEY || !event.newValue) {
      return;
    }
    try {
      apply(JSON.parse(event.newValue));
    } catch {
      apply(DEFAULT_SELECTION);
    }
  }

  onMounted(() => window.addEventListener("storage", onStorage));
  onBeforeUnmount(() => window.removeEventListener("storage", onStorage));

  function save(): void {
    saveAvatarSelection(selection);
  }

  return {
    ...toRefs(selection),
    selection,
    save,
  };
}
