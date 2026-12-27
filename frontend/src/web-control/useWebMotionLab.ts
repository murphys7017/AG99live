import { computed, onBeforeUnmount, onMounted, ref, watch, type Ref } from "vue";
import type { SemanticAxisProfile } from "../types/semantic-axis-profile.js";
import {
  extractMotionPlaybackRecords,
  type MotionLabPreview,
  type MotionLabRawEvent,
} from "../types/motionLab.js";

interface MotionLabApi {
  post: <T>(path: string, body: unknown) => Promise<T>;
}

interface MotionLabInputs {
  platformId: Readonly<Ref<string>>;
  ardyPreviewProfile: Readonly<Ref<SemanticAxisProfile | null>>;
  active: Readonly<Ref<boolean>>;
  api: MotionLabApi;
}

export function useWebMotionLab(inputs: MotionLabInputs) {
  const events = ref<MotionLabRawEvent[]>([]);
  const status = ref("");
  const connected = ref(false);
  const previewPending = ref(false);
  const previewStatus = ref("");
  const ardyPreviewStatus = ref("");
  const playbackRecords = computed(() => extractMotionPlaybackRecords(events.value));

  let subscription: string | undefined;
  let subscriptionGeneration = 0;
  let previewGeneration = 0;
  let mounted = false;
  let currentPlatformId = inputs.platformId.value;

  function stopSubscription(): void {
    subscriptionGeneration += 1;
    if (subscription) {
      void window.AstrBotPluginView?.unsubscribeSSE(subscription).catch(() => {});
      subscription = undefined;
    }
  }

  function resetPlatformState(): void {
    events.value = [];
    status.value = "";
    connected.value = false;
    previewStatus.value = "";
    ardyPreviewStatus.value = "";
    previewGeneration += 1;
    previewPending.value = false;
  }

  function applySnapshot(data: Record<string, unknown>): void {
    if (
      (typeof data.platform_id === "string" && data.platform_id !== inputs.platformId.value)
      || typeof data.connected !== "boolean"
      || !Array.isArray(data.events)
    ) {
      return;
    }
    events.value = data.events
      .map(readMotionLabEvent)
      .filter((event): event is MotionLabRawEvent => event !== null);
    connected.value = data.connected;
    status.value = data.connected
      ? "桌面端已连接，动作事件实时推送中。"
      : "桌面端当前未连接，显示最近一次保存的事件。";
  }

  function mergeEvent(value: unknown): void {
    const event = readMotionLabEvent(value);
    if (!event) return;
    const next = new Map(events.value.map((item) => [item.id, item]));
    next.set(event.id, event);
    events.value = [...next.values()]
      .sort((left, right) => right.created_at.localeCompare(left.created_at))
      .slice(0, 160);
  }

  async function startSubscription(): Promise<void> {
    const platformId = inputs.platformId.value;
    if (!platformId || !inputs.active.value || document.hidden) return;
    const generation = subscriptionGeneration;
    status.value = "正在连接动作事件流…";

    try {
      const bridge = window.AstrBotPluginView;
      if (!bridge) {
        throw new Error("请从 AstrBot 控制面板的 AG99live 插件页面打开此界面。");
      }
      await bridge.ready();
      if (!isCurrentSubscription(generation, platformId)) return;

      const nextSubscription = await bridge.subscribeSSE("control/motion-lab/events", {
        onMessage: (message) => {
          if (!isCurrentSubscription(generation, platformId)) return;
          const payload = asRecord(message.parsed);
          if (!payload) return;
          if (payload.type === "snapshot") {
            applySnapshot(payload);
          } else if (payload.type === "motion") {
            mergeEvent(payload.event);
          } else if (payload.type === "status" && typeof payload.connected === "boolean") {
            connected.value = payload.connected;
            status.value = payload.connected
              ? "桌面端已连接，动作事件实时推送中。"
              : "桌面端当前未连接，显示最近一次保存的事件。";
          }
        },
        onError: () => {
          if (isCurrentSubscription(generation, platformId)) {
            status.value = "动作事件连接中断，请刷新页面重连。";
          }
        },
        onClose: () => {
          if (isCurrentSubscription(generation, platformId)) {
            status.value = "动作事件连接已关闭，请刷新页面重连。";
          }
        },
      }, { platform_id: platformId });

      if (!isCurrentSubscription(generation, platformId)) {
        await bridge.unsubscribeSSE(nextSubscription);
      } else {
        subscription = nextSubscription;
      }
    } catch (error) {
      if (!isCurrentSubscription(generation, platformId)) return;
      connected.value = false;
      status.value = `动作事件连接失败：${error instanceof Error ? error.message : String(error)}`;
    }
  }

  function isCurrentSubscription(generation: number, platformId: string): boolean {
    return generation === subscriptionGeneration && inputs.platformId.value === platformId;
  }

  function reconcileSubscription(): void {
    stopSubscription();
    if (mounted) void startSubscription();
  }

  watch([inputs.platformId, inputs.active], ([platformId]) => {
    if (platformId !== currentPlatformId) {
      currentPlatformId = platformId;
      resetPlatformState();
    }
    reconcileSubscription();
  }, { flush: "sync" });

  function onVisibilityChange(): void {
    if (document.hidden) {
      stopSubscription();
      return;
    }
    reconcileSubscription();
  }

  onMounted(() => {
    mounted = true;
    document.addEventListener("visibilitychange", onVisibilityChange);
    reconcileSubscription();
  });
  onBeforeUnmount(() => {
    mounted = false;
    document.removeEventListener("visibilitychange", onVisibilityChange);
    stopSubscription();
    previewGeneration += 1;
  });

  async function previewMotion(preview: MotionLabPreview): Promise<void> {
    const platformId = inputs.platformId.value;
    if (!platformId || previewPending.value) return;

    const generation = ++previewGeneration;
    previewPending.value = true;
    previewStatus.value = "";
    try {
      const result = await inputs.api.post<{ ok: boolean; reason: string }>(
        "control/motion-lab/preview",
        { platform_id: platformId, ...preview },
      );
      if (!isCurrentPreview(generation, platformId)) return;
      const reasons: Record<string, string> = {
        desktop_client_offline: "桌面端已断开连接。",
        motion_preview_desktop_busy: "桌面端正在对话、录音或执行动作，请稍后再试。",
        motion_preview_busy: "已有一条播放请求正在处理。",
        manual_preview_rejected_conversation_motion_active: "对话动作正在播放，请稍后再试。",
        motion_preview_model_unavailable: "桌面端尚未加载模型。",
        motion_preview_timeout: "桌面端未确认播放请求，请确认客户端已更新并重新连接。",
        manual_preview_recorded_plan_profile_mismatch: "记录的模型参数与当前模型不匹配。",
        motion_preview_motion_unsupported: "当前桌面端无法执行这条动作记录。",
      };
      previewStatus.value = result.ok
        ? "桌面端已接受播放请求。"
        : reasons[result.reason] ?? `动作播放失败（${result.reason}）。`;
    } catch (error) {
      if (isCurrentPreview(generation, platformId)) {
        previewStatus.value = `动作播放请求失败：${error instanceof Error ? error.message : String(error)}`;
      }
    } finally {
      if (generation === previewGeneration) previewPending.value = false;
    }
  }

  async function previewArdyMotion(prompt: string): Promise<void> {
    const platformId = inputs.platformId.value;
    const profile = inputs.ardyPreviewProfile.value;
    const normalizedPrompt = prompt.trim();
    if (!platformId || !profile || !inputs.active.value || !connected.value
      || previewPending.value || !normalizedPrompt) return;

    const generation = ++previewGeneration;
    previewPending.value = true;
    ardyPreviewStatus.value = "";
    try {
      const result = await inputs.api.post<{ ok: boolean; reason: string }>(
        "control/motion-lab/ardy-preview",
        {
          platform_id: platformId,
          prompt: normalizedPrompt,
          target: {
            model_id: profile.model_id,
            profile_id: profile.profile_id,
            revision: profile.revision,
            source_hash: profile.source_hash,
          },
        },
      );
      if (!isCurrentPreview(generation, platformId)) return;
      const reasons: Record<string, string> = {
        ardy_motion_disabled: "请先在系统设置中启用 ARDY 身体动作验证。",
        ardy_service_url_required: "请先配置 Windows ARDY 服务地址。",
        ardy_service_url_invalid: "ARDY 服务地址必须是有效的 ws:// 或 wss:// 地址。",
        ardy_motion_preview_payload_too_large: "ARDY 提示词请求内容过大。",
        ardy_service_connection_failed: "无法连接 Windows ARDY 服务，请检查服务和地址。",
        ardy_service_disconnected: "Windows ARDY 服务在生成期间断开连接。",
        ardy_service_protocol_mismatch: "Windows ARDY 服务协议版本不匹配。",
        ardy_service_busy: "Windows ARDY 服务正在处理另一个动作请求。",
        ardy_service_completion_invalid: "动作完成回执与本次生成不一致，请核对服务版本。",
        ardy_service_frame_progress_invalid: "ARDY 服务的动作帧号发生回退，已拒绝本次预览。",
        ardy_settings_changed: "ARDY 配置已变更，本次预览已取消。",
        ardy_preview_interrupted: "对话或输入已开始，本次预览已取消。",
        ardy_preview_target_invalid: "未取得有效模型配置，请重新加载控制台。",
        ardy_cli_start_failed: "Windows ARDY 服务无法启动动作生成进程。",
        ardy_motion_timeout: "ARDY 动作生成超时。",
        ardy_profile_unavailable: "当前模型没有可用的 Semantic Axis Profile。",
        ardy_prompt_invalid: "请输入不超过 512 个字符的单行英文动作描述，不能使用 quit 或 exit。",
        body_motion_track_profile_mismatch: "模型或 Profile 已变更，请刷新页面后重试。",
        body_motion_preview_expired: "轨迹已过期，请检查网络及桌面与服务器的时钟。",
        motion_preview_model_unavailable: "桌面端尚未加载当前模型。",
        body_motion_track_rejected: "桌面端拒绝了这条身体动作轨迹。",
        desktop_client_offline: "桌面端已断开连接。",
        desktop_client_send_failed: "动作轨迹未能送达桌面端。",
        motion_preview_desktop_busy: "桌面端正在对话、录音或播放，请稍后再试。",
        motion_preview_busy: "已有动作预览请求正在处理。",
        motion_preview_timeout: "桌面端未在时限内确认动作轨迹。",
      };
      ardyPreviewStatus.value = result.ok
        ? "桌面端已接受 ARDY 身体动作轨迹。"
        : reasons[result.reason] ?? `ARDY 动作预览失败（${result.reason}）。`;
    } catch (error) {
      if (isCurrentPreview(generation, platformId)) {
        ardyPreviewStatus.value = `ARDY 预览请求失败：${error instanceof Error ? error.message : String(error)}`;
      }
    } finally {
      if (generation === previewGeneration) previewPending.value = false;
    }
  }

  function isCurrentPreview(generation: number, platformId: string): boolean {
    return generation === previewGeneration && inputs.platformId.value === platformId;
  }

  return {
    connected,
    events,
    ardyPreviewStatus,
    playbackRecords,
    previewArdyMotion,
    previewMotion,
    previewPending,
    previewStatus,
    status,
  };
}

function readMotionLabEvent(value: unknown): MotionLabRawEvent | null {
  const event = asRecord(value);
  const raw = asRecord(event?.raw);
  if (
    !event
    || typeof event.id !== "string"
    || !event.id
    || typeof event.created_at !== "string"
    || typeof event.event_type !== "string"
    || !raw
  ) {
    return null;
  }
  return { ...event, raw } as MotionLabRawEvent;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}
