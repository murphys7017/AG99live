import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import {
  loadModelViewScale, loadSpeechVolume, MAX_MODEL_VIEW_SCALE,
  MIN_MODEL_VIEW_SCALE, MODEL_VIEW_OFFSET_X_KEY, MODEL_VIEW_OFFSET_Y_KEY,
  MODEL_VIEW_SCALE_KEY, MAX_MODEL_VIEW_OFFSET, MIN_MODEL_VIEW_OFFSET,
  loadModelViewOffsetX, loadModelViewOffsetY, saveModelViewOffsetX,
  saveModelViewOffsetY, saveModelViewScale,
  saveSpeechVolume, SPEECH_VOLUME_KEY,
} from "../app/petPreferences";
import { listMicrophoneInputDevices } from "../adapter-connection/runtime/microphoneDevices";
import { useDesktopBridge } from "../desktop-bridge/useDesktopBridge";
import { DEFAULT_ADAPTER_ADDRESS } from "../adapter-connection/core/address";
import {
  createPttKeyBindingFromKeyboardEvent,
  normalizePttKeyBinding,
} from "../adapter-connection/core/pttKeyBinding";
import {
  MAX_MOTION_INTENSITY_SCALE,
  MIN_MOTION_INTENSITY_SCALE,
  MOTION_INTENSITY_SCALE_STEP,
  applyModelEngineSettings,
  cloneModelEngineSettings,
} from "../model-engine/settings";
import {
  MAX_PHYSICS_RESPONSE_SCALE,
  MIN_PHYSICS_RESPONSE_SCALE,
  PHYSICS_RESPONSE_SCALE_STEP,
  MAX_LIVE2D_RENDER_DPR_CAP,
  MIN_LIVE2D_RENDER_DPR_CAP,
  LIVE2D_RENDER_DPR_CAP_STEP,
  applyLive2dPresentationSettingsSnapshot,
  cloneLive2dPresentationSettings,
} from "../live2d-renderer/settings";
import { DEFAULT_ASTRBOT_WEBUI_URL } from "../app/webControlUrl";
import {
  CURSOR_GAZE_SETTINGS_KEY,
  DEFAULT_CURSOR_GAZE_SETTINGS,
  MAX_CURSOR_GAZE_POLL_INTERVAL_MS,
  MAX_CURSOR_GAZE_STATIONARY_DISTANCE_PX,
  MAX_CURSOR_GAZE_DWELL_MS,
  MIN_CURSOR_GAZE_POLL_INTERVAL_MS,
  MIN_CURSOR_GAZE_STATIONARY_DISTANCE_PX,
  MIN_CURSOR_GAZE_DWELL_MS,
  CURSOR_GAZE_POLL_INTERVAL_STEP_MS,
  CURSOR_GAZE_DWELL_STEP_MS,
  CURSOR_GAZE_STATIONARY_DISTANCE_STEP_PX,
  loadCursorGazeSettings,
  saveCursorGazeSetting,
} from "../app/cursorGazeSettings";
import {
  MAX_PMX_IDLE_STRENGTH,
  MIN_PMX_IDLE_STRENGTH,
  PMX_IDLE_STRENGTH_STEP,
  usePmxIdlePreferences,
} from "../avatar3d/pmxIdlePreferences";

export function useSettingsWindow() {
  const bridge = useDesktopBridge();
  const draftAddress = ref(bridge.state.snapshot.adapterAddress);
  const webControlUrl = ref(DEFAULT_ASTRBOT_WEBUI_URL);
  const webControlStatus = ref("");
  const webControlBusy = ref(true);
  let savedWebControlUrl = DEFAULT_ASTRBOT_WEBUI_URL;
  const desktopScreenshotOnSendEnabled = ref(
    bridge.state.snapshot.desktopScreenshotOnSendEnabled,
  );
  const microphoneDeviceId = ref(bridge.state.snapshot.microphoneDeviceId);
  const microphoneDeviceStatus = ref("");
  const speechVolumePercent = ref(Math.round(loadSpeechVolume() * 100));
  const modelViewScale = ref(loadModelViewScale());
  const modelViewOffsetX = ref(loadModelViewOffsetX());
  const modelViewOffsetY = ref(loadModelViewOffsetY());
  const pttModeEnabled = ref(bridge.state.snapshot.pttModeEnabled);
  const pttKeyBinding = ref(
    normalizePttKeyBinding(bridge.state.snapshot.pttKeyBinding),
  );
  const pttKeyCaptureActive = ref(false);
  const pttKeyStatus = ref("");
  const administratorRestartStatus = ref("");
  const motionEngineSettings = reactive(
    cloneModelEngineSettings(bridge.state.snapshot.motionEngineSettings),
  );
  const live2dPresentationSettings = reactive(
    cloneLive2dPresentationSettings(
      bridge.state.snapshot.live2dPresentationSettings,
    ),
  );
  const cursorGazeSettings = reactive(loadCursorGazeSettings());
  const {
    preferences: pmxIdlePreferences,
    save: savePmxIdlePreferences,
  } = usePmxIdlePreferences();
  let removePttCaptureListener: (() => void) | null = null;

  watch(
    () => bridge.state.snapshot.adapterAddress,
    (nextValue) => {
      draftAddress.value = nextValue;
    },
  );

  watch(
    () => bridge.state.snapshot.desktopScreenshotOnSendEnabled,
    (nextValue) => {
      desktopScreenshotOnSendEnabled.value = nextValue;
    },
  );

  watch(
    () => bridge.state.snapshot.microphoneDeviceId,
    (nextValue) => {
      microphoneDeviceId.value = nextValue;
    },
  );

  watch(
    () => bridge.state.snapshot.pttModeEnabled,
    (nextValue) => {
      pttModeEnabled.value = nextValue;
    },
  );

  watch(
    () => bridge.state.snapshot.pttKeyBinding,
    (nextValue) => {
      pttKeyBinding.value = normalizePttKeyBinding(nextValue);
    },
    { deep: true },
  );

  watch(
    () => bridge.state.snapshot.motionEngineSettings,
    (nextValue) => {
      applyModelEngineSettings(motionEngineSettings, nextValue);
    },
    { deep: true },
  );

  watch(
    () => bridge.state.snapshot.live2dPresentationSettings,
    (nextValue) => {
      applyLive2dPresentationSettingsSnapshot(
        live2dPresentationSettings,
        nextValue,
      );
    },
    { deep: true },
  );

  const statusLabel = computed(() => {
    if (bridge.state.snapshot.connectionState === "synced") {
      return "模型已同步";
    }
    if (bridge.state.snapshot.connectionState === "connecting") {
      return "连接中";
    }
    if (bridge.state.snapshot.connectionState === "error") {
      return "连接异常";
    }
    if (bridge.state.snapshot.connectionState === "linked") {
      return "适配器已连接";
    }
    return "尚未连接";
  });

  function applyAddress(): void {
    bridge.sendCommand({ type: "set_address", address: draftAddress.value });
  }

  function connectAdapter(): void {
    bridge.sendCommand({ type: "connect", address: draftAddress.value });
  }

  function disconnectAdapter(): void {
    bridge.sendCommand({ type: "disconnect" });
  }

  function toggleSubtitleWindow(): void {
    desktopHostPort.getApi()?.toggleSubtitleWindow();
  }

  function requestModelProjectionSync(): void {
    bridge.sendCommand({ type: "request_model_projection_sync" });
  }

  async function saveWebControlUrl(): Promise<boolean> {
    const desktop = desktopHostPort.getApi();
    if (!desktop || webControlBusy.value) return false;
    webControlBusy.value = true;
    webControlStatus.value = "";
    try {
      webControlUrl.value = await desktop.setWebControlUrl(webControlUrl.value);
      savedWebControlUrl = webControlUrl.value;
      webControlStatus.value = "Web 控制面板地址已保存。";
      return true;
    } catch {
      webControlStatus.value = "保存失败，请检查 HTTP/HTTPS 基址和本机配置目录是否可写。";
      return false;
    } finally {
      webControlBusy.value = false;
    }
  }

  async function openWebControlPanel(): Promise<void> {
    if (webControlBusy.value) return;
    if (webControlUrl.value !== savedWebControlUrl && !await saveWebControlUrl()) return;
    try {
      if (await desktopHostPort.getApi()?.openWebControlPanel()) return;
    } catch {
      // The native entry reports browser-launch failures; keep the local status useful too.
    }
    webControlStatus.value = "无法打开默认浏览器。";
  }

  onMounted(async () => {
    try {
      const currentUrl = await desktopHostPort.getApi()?.getWebControlUrl();
      if (currentUrl) {
        webControlUrl.value = currentUrl;
        savedWebControlUrl = currentUrl;
      }
    } catch {
      webControlStatus.value = "无法读取 Web 控制面板地址。";
    } finally {
      webControlBusy.value = false;
    }
  });

  function applyDesktopScreenshotOnSend(): void {
    bridge.sendCommand({
      type: "set_desktop_screenshot_on_send",
      enabled: desktopScreenshotOnSendEnabled.value,
    });
  }

  function applyMicrophoneDevice(): void {
    bridge.sendCommand({
      type: "set_microphone_device",
      deviceId: microphoneDeviceId.value,
    });
  }

  function applySpeechVolume(): void {
    saveSpeechVolume(speechVolumePercent.value / 100);
    bridge.sendCommand({
      type: "persist_desktop_setting",
      key: "speech_volume",
      value: String(speechVolumePercent.value / 100),
    });
  }

  function applyModelViewScale(): void {
    saveModelViewScale(modelViewScale.value);
    bridge.sendCommand({
      type: "persist_desktop_setting",
      key: "model_view_scale",
      value: String(modelViewScale.value),
    });
  }

  function applyModelViewOffset(): void {
    saveModelViewOffsetX(modelViewOffsetX.value);
    saveModelViewOffsetY(modelViewOffsetY.value);
    bridge.sendCommand({
      type: "persist_desktop_setting",
      key: "model_view_offset_x",
      value: String(modelViewOffsetX.value),
    });
    bridge.sendCommand({
      type: "persist_desktop_setting",
      key: "model_view_offset_y",
      value: String(modelViewOffsetY.value),
    });
  }

  function onPetPreferenceChanged(event: StorageEvent): void {
    if (event.key === SPEECH_VOLUME_KEY) {
      speechVolumePercent.value = Math.round(loadSpeechVolume() * 100);
    } else if (event.key === MODEL_VIEW_SCALE_KEY) {
      modelViewScale.value = loadModelViewScale();
    } else if (event.key === MODEL_VIEW_OFFSET_X_KEY) {
      modelViewOffsetX.value = loadModelViewOffsetX();
    } else if (event.key === MODEL_VIEW_OFFSET_Y_KEY) {
      modelViewOffsetY.value = loadModelViewOffsetY();
    } else if (event.key === CURSOR_GAZE_SETTINGS_KEY) {
      Object.assign(cursorGazeSettings, loadCursorGazeSettings());
    }
  }

  onMounted(() => window.addEventListener("storage", onPetPreferenceChanged));

  async function refreshMicrophoneDevices(): Promise<void> {
    microphoneDeviceStatus.value = "正在刷新麦克风设备...";
    try {
      const devices = await listMicrophoneInputDevices({ requestPermission: true });
      bridge.sendCommand({ type: "set_microphone_devices", devices });
      microphoneDeviceStatus.value = devices.length
        ? `已发现 ${devices.length} 个麦克风设备。`
        : "没有发现可用的麦克风设备。";
    } catch (error) {
      const message = error instanceof Error ? error.message : "麦克风设备刷新失败。";
      microphoneDeviceStatus.value = `麦克风设备刷新失败：${message}`;
      console.warn("[SettingsWindow] failed to refresh microphone devices.", error);
    }
  }

  function applyLive2dPresentationSettings(): void {
    bridge.sendCommand({
      type: "set_live2d_presentation_settings",
      settings: cloneLive2dPresentationSettings(live2dPresentationSettings),
    });
  }

  function applyCursorGazeSetting(
    key: keyof typeof cursorGazeSettings,
  ): void {
    saveCursorGazeSetting(key, cursorGazeSettings[key]);
  }

  function resetCursorGazeSettings(): void {
    Object.assign(cursorGazeSettings, DEFAULT_CURSOR_GAZE_SETTINGS);
    for (const key of Object.keys(DEFAULT_CURSOR_GAZE_SETTINGS) as Array<keyof typeof cursorGazeSettings>) {
      saveCursorGazeSetting(key, cursorGazeSettings[key]);
    }
  }

  function applyPttModeEnabled(): void {
    bridge.sendCommand({
      type: "set_ptt_mode",
      enabled: pttModeEnabled.value,
    });
  }

  function startPttKeyCapture(): void {
    pttKeyCaptureActive.value = true;
    pttKeyStatus.value = "请按下新的按键。";
    installPttCaptureListener();
  }

  async function restartAsAdministrator(): Promise<void> {
    administratorRestartStatus.value = "正在请求管理员权限...";
    const requested = await desktopHostPort.getApi()?.restartAsAdministrator?.();
    if (!requested) {
      administratorRestartStatus.value = "管理员重启请求失败，请手动右键应用并选择“以管理员身份运行”。";
    }
  }

  function capturePttKey(event: KeyboardEvent): void {
    if (!pttKeyCaptureActive.value) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    const binding = createPttKeyBindingFromKeyboardEvent(event);
    pttKeyBinding.value = binding;
    pttKeyCaptureActive.value = false;
    removePttCaptureListener?.();
    removePttCaptureListener = null;
    pttKeyStatus.value = binding.uiohookKeycode === null
      ? `${binding.label} 已保存；当前只能在桌宠窗口获得焦点时触发。`
      : `${binding.label} 已保存。`;
    bridge.sendCommand({
      type: "set_ptt_key_binding",
      binding,
    });
  }

  function installPttCaptureListener(): void {
    removePttCaptureListener?.();
    document.addEventListener("keydown", capturePttKey, { capture: true });
    removePttCaptureListener = () => {
      document.removeEventListener("keydown", capturePttKey, { capture: true });
    };
  }

  onBeforeUnmount(() => {
    window.removeEventListener("storage", onPetPreferenceChanged);
    removePttCaptureListener?.();
  });

  function applyMotionEngineSettings(): void {
    bridge.sendCommand({
      type: "set_motion_engine_settings",
      settings: cloneModelEngineSettings(motionEngineSettings),
    });
  }

  function formatScale(value: unknown): string {
    const numeric = Number(value);
    if (!Number.isFinite(numeric)) {
      return "1.00";
    }
    return numeric.toFixed(2);
  }

  function resetMotionEngineSettings(): void {
    applyModelEngineSettings(motionEngineSettings, undefined);
    applyMotionEngineSettings();
  }

  function resetLive2dQualitySettings(): void {
    applyLive2dPresentationSettingsSnapshot(live2dPresentationSettings, undefined);
    applyLive2dPresentationSettings();
  }

  function resetModelViewSettings(): void {
    modelViewScale.value = 1;
    modelViewOffsetX.value = 0;
    modelViewOffsetY.value = 0;
    applyModelViewScale();
    applyModelViewOffset();
  }

  return {
    bridgeState: bridge.state,
    draftAddress,
    webControlUrl,
    webControlStatus,
    webControlBusy,
    saveWebControlUrl,
    openWebControlPanel,
    desktopScreenshotOnSendEnabled,
    microphoneDeviceId,
    microphoneDeviceStatus,
    speechVolumePercent,
    modelViewScale,
    modelViewOffsetX,
    modelViewOffsetY,
    modelViewScaleMin: MIN_MODEL_VIEW_SCALE,
    modelViewScaleMax: MAX_MODEL_VIEW_SCALE,
    modelViewOffsetMin: MIN_MODEL_VIEW_OFFSET,
    modelViewOffsetMax: MAX_MODEL_VIEW_OFFSET,
    pttModeEnabled,
    pttKeyBinding,
    pttKeyCaptureActive,
    pttKeyStatus,
    administratorRestartStatus,
    restartAsAdministrator,
    motionEngineSettings,
    live2dPresentationSettings,
    cursorGazeSettings,
    pmxIdlePreferences,
    statusLabel,
    defaultAdapterAddress: DEFAULT_ADAPTER_ADDRESS,
    motionIntensityMin: MIN_MOTION_INTENSITY_SCALE,
    motionIntensityMax: MAX_MOTION_INTENSITY_SCALE,
    motionIntensityStep: MOTION_INTENSITY_SCALE_STEP,
    physicsResponseMin: MIN_PHYSICS_RESPONSE_SCALE,
    physicsResponseMax: MAX_PHYSICS_RESPONSE_SCALE,
    physicsResponseStep: PHYSICS_RESPONSE_SCALE_STEP,
    renderDprCapMin: MIN_LIVE2D_RENDER_DPR_CAP,
    renderDprCapMax: MAX_LIVE2D_RENDER_DPR_CAP,
    renderDprCapStep: LIVE2D_RENDER_DPR_CAP_STEP,
    cursorGazePollIntervalMin: MIN_CURSOR_GAZE_POLL_INTERVAL_MS,
    cursorGazePollIntervalMax: MAX_CURSOR_GAZE_POLL_INTERVAL_MS,
    cursorGazePollIntervalStep: CURSOR_GAZE_POLL_INTERVAL_STEP_MS,
    cursorGazeDwellMin: MIN_CURSOR_GAZE_DWELL_MS,
    cursorGazeDwellMax: MAX_CURSOR_GAZE_DWELL_MS,
    cursorGazeDwellStep: CURSOR_GAZE_DWELL_STEP_MS,
    cursorGazeDistanceMin: MIN_CURSOR_GAZE_STATIONARY_DISTANCE_PX,
    cursorGazeDistanceMax: MAX_CURSOR_GAZE_STATIONARY_DISTANCE_PX,
    cursorGazeDistanceStep: CURSOR_GAZE_STATIONARY_DISTANCE_STEP_PX,
    pmxIdleStrengthMin: MIN_PMX_IDLE_STRENGTH,
    pmxIdleStrengthMax: MAX_PMX_IDLE_STRENGTH,
    pmxIdleStrengthStep: PMX_IDLE_STRENGTH_STEP,
    applyAddress,
    connectAdapter,
    disconnectAdapter,
    toggleSubtitleWindow,
    applyDesktopScreenshotOnSend,
    applyMicrophoneDevice,
    applySpeechVolume,
    applyModelViewScale,
    applyModelViewOffset,
    refreshMicrophoneDevices,
    applyLive2dPresentationSettings,
    applyCursorGazeSetting,
    resetCursorGazeSettings,
    savePmxIdlePreferences,
    applyPttModeEnabled,
    startPttKeyCapture,
    capturePttKey,
    applyMotionEngineSettings,
    resetMotionEngineSettings,
    resetLive2dQualitySettings,
    resetModelViewSettings,
    requestModelProjectionSync,
    formatScale,
  };
}
import { desktopHostPort } from "../desktop-bridge/desktopHostPort.js";
