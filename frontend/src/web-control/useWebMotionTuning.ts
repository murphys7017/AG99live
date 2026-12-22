import { ref, watch, type Ref } from "vue";
import type {
  DesktopMotionTuningSample,
  DesktopMotionTuningSamplesStatus,
  DesktopSemanticAxisProfileSaveResult,
} from "../types/desktop.js";
import type { SemanticAxisProfile } from "../types/semantic-axis-profile.js";
import {
  normalizeMotionTuningSamplesStatePayload,
  serializeMotionTuningSample,
} from "../adapter-connection/features/motionTuningPayload.js";

interface MotionTuningApi {
  get: <T>(path: string, params?: Record<string, string | number | boolean>) => Promise<T>;
  post: <T>(path: string, body: unknown) => Promise<T>;
}

interface MotionTuningCallbacks {
  showError: (error: unknown) => void;
  showNotice: (notice: string) => void;
}

interface MotionTuningInputs {
  platformId: Readonly<Ref<string>>;
  activeModelName: Readonly<Ref<string>>;
  selectedModelName: Ref<string>;
  api: MotionTuningApi;
  callbacks: MotionTuningCallbacks;
}

type ProfileResponse = {
  model_name: string;
  profile: SemanticAxisProfile;
};

const EMPTY_STATUS: DesktopMotionTuningSamplesStatus = {
  rootError: "",
  loadError: "",
  diagnostics: [],
  effectiveExamples: [],
};

export function useWebMotionTuning(inputs: MotionTuningInputs) {
  const profile = ref<SemanticAxisProfile | null>(null);
  const profileSaveResult = ref<DesktopSemanticAxisProfileSaveResult | null>(null);
  const samples = ref<DesktopMotionTuningSample[]>([]);
  const samplesStatus = ref<DesktopMotionTuningSamplesStatus>(EMPTY_STATUS);
  let profileLoadRevision = 0;
  let profileSaveRevision = 0;
  let samplesLoadRevision = 0;

  function currentModelName(): string {
    return inputs.selectedModelName.value || inputs.activeModelName.value;
  }

  function resetPlatformState(): void {
    profileLoadRevision += 1;
    profileSaveRevision += 1;
    samplesLoadRevision += 1;
    profile.value = null;
    profileSaveResult.value = null;
    samples.value = [];
    samplesStatus.value = EMPTY_STATUS;
  }

  watch(inputs.platformId, resetPlatformState, { flush: "sync" });

  async function loadProfile(): Promise<void> {
    const platformId = inputs.platformId.value;
    if (!platformId) return;
    const revision = ++profileLoadRevision;
    const modelName = currentModelName();
    const isCurrent = () => revision === profileLoadRevision
      && inputs.platformId.value === platformId
      && currentModelName() === modelName;
    try {
      const response = await inputs.api.get<ProfileResponse>("control/profile", {
        platform_id: platformId,
        model_name: modelName,
      });
      if (!isCurrent()) return;
      inputs.selectedModelName.value = response.model_name;
      profile.value = response.profile;
    } catch (error) {
      if (!isCurrent()) return;
      profile.value = null;
      if (error instanceof Error && !error.message.includes("semantic_axis_profile_not_found")) {
        inputs.callbacks.showError(error);
      }
    }
  }

  async function saveProfile(payload: {
    requestId: string;
    modelName: string;
    profileId: string;
    expectedRevision: number;
    profile: SemanticAxisProfile;
  }): Promise<void> {
    const platformId = inputs.platformId.value;
    if (!platformId) return;
    const revision = ++profileSaveRevision;
    const isCurrent = () => revision === profileSaveRevision
      && inputs.platformId.value === platformId
      && currentModelName() === payload.modelName;
    try {
      const result = await inputs.api.post<DesktopSemanticAxisProfileSaveResult>(
        "control/profile",
        {
          platform_id: platformId,
          request_id: payload.requestId,
          model_name: payload.modelName,
          profile_id: payload.profileId,
          expected_revision: payload.expectedRevision,
          profile: payload.profile,
        },
      );
      if (!isCurrent()) return;
      profileSaveResult.value = result;
      await loadProfile();
      if (!isCurrent()) return;
      inputs.callbacks.showNotice("Profile 已保存。");
    } catch (error) {
      if (!isCurrent()) return;
      profileSaveResult.value = {
        requestId: payload.requestId,
        ok: false,
        modelName: payload.modelName,
        profileId: payload.profileId,
        expectedRevision: payload.expectedRevision,
        errorCode: "web_control_save_failed",
        message: error instanceof Error ? error.message : String(error),
        receivedAt: new Date().toISOString(),
      };
      inputs.callbacks.showError(error);
    }
  }

  async function loadSamples(): Promise<void> {
    const platformId = inputs.platformId.value;
    if (!platformId) return;
    const revision = ++samplesLoadRevision;
    try {
      const response = await inputs.api.get<unknown>("control/samples", {
        platform_id: platformId,
      });
      if (revision !== samplesLoadRevision || inputs.platformId.value !== platformId) return;
      applySamples(response);
    } catch (error) {
      if (revision === samplesLoadRevision && inputs.platformId.value === platformId) {
        inputs.callbacks.showError(error);
      }
    }
  }

  async function saveSample(sample: DesktopMotionTuningSample): Promise<void> {
    const platformId = inputs.platformId.value;
    if (!platformId) return;
    try {
      const response = await inputs.api.post<unknown>("control/samples", {
        platform_id: platformId,
        sample: serializeMotionTuningSample(sample),
      });
      if (inputs.platformId.value !== platformId) return;
      samplesLoadRevision += 1;
      applySamples(response);
      inputs.callbacks.showNotice("动作样例已保存。");
    } catch (error) {
      if (inputs.platformId.value === platformId) inputs.callbacks.showError(error);
    }
  }

  async function deleteSample(sampleId: string): Promise<void> {
    const platformId = inputs.platformId.value;
    if (!platformId) return;
    try {
      const response = await inputs.api.post<unknown>("control/samples/delete", {
        platform_id: platformId,
        sample_id: sampleId,
      });
      if (inputs.platformId.value !== platformId) return;
      samplesLoadRevision += 1;
      applySamples(response);
      inputs.callbacks.showNotice("动作样例已删除。");
    } catch (error) {
      if (inputs.platformId.value === platformId) inputs.callbacks.showError(error);
    }
  }

  function applySamples(response: unknown): void {
    const normalized = normalizeMotionTuningSamplesStatePayload(response);
    samples.value = normalized.samples;
    samplesStatus.value = normalized.status;
  }

  return {
    deleteSample,
    loadProfile,
    loadSamples,
    profile,
    profileSaveResult,
    samples,
    samplesStatus,
    saveProfile,
    saveSample,
  };
}
