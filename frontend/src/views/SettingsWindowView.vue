<script setup lang="ts">
import { onMounted } from "vue";
import DesktopWindowPanel from "../components/DesktopWindowPanel.vue";
import { useSettingsWindow } from "../settings/useSettingsWindow";
import Esp32DisplaySettingsCard from "../esp32-display/Esp32DisplaySettingsCard.vue";
import SpoutSettingsCard from "../spout/SpoutSettingsCard.vue";
import { useAvatarSelection } from "../avatar3d/selection";

const {
  bridgeState,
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
  modelViewScaleMin,
  modelViewScaleMax,
  modelViewOffsetMin,
  modelViewOffsetMax,
  pttModeEnabled,
  pttKeyBinding,
  pttKeyCaptureActive,
  pttKeyStatus,
  administratorRestartStatus,
  motionEngineSettings,
  live2dPresentationSettings,
  statusLabel,
  defaultAdapterAddress,
  motionIntensityMin,
  motionIntensityMax,
  motionIntensityStep,
  physicsResponseMin,
  physicsResponseMax,
  physicsResponseStep,
  renderDprCapMin,
  renderDprCapMax,
  renderDprCapStep,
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
  applyPttModeEnabled,
  startPttKeyCapture,
  restartAsAdministrator,
  capturePttKey,
  applyMotionEngineSettings,
  resetLive2dPresentationSettings,
  resetMotionEngineSettings,
  requestModelProjectionSync,
  formatScale,
} = useSettingsWindow();
const {
  kind: avatarKind,
  pmxModelPath,
  save: saveAvatarSelection,
} = useAvatarSelection();

onMounted(() => {
  requestModelProjectionSync();
});
</script>

<template>
  <DesktopWindowPanel title="系统设置" subtitle="AG99live Desktop">
    <div class="settings-sections">
      <section class="settings-section">
        <header class="settings-section__header">
          <p>01 / CONNECTION</p>
          <div>
            <h2>连接与语音</h2>
            <span>管理 AstrBot 连接、麦克风与播放音量。</span>
          </div>
        </header>
        <div class="settings-grid">
      <article class="settings-card">
        <div class="settings-card__header"><h2>Web 控制面板</h2></div>
        <label for="astrbot-webui-url">AstrBot WebUI 地址</label>
        <input
          id="astrbot-webui-url"
          v-model="webControlUrl"
          type="url"
          class="settings-card__input"
          maxlength="255"
          :disabled="webControlBusy"
        />
        <div class="settings-card__actions">
          <button type="button" class="settings-card__button" :disabled="webControlBusy" @click="openWebControlPanel">打开控制面板</button>
          <button type="button" class="settings-card__button settings-card__button--ghost" :disabled="webControlBusy" @click="saveWebControlUrl">保存地址</button>
        </div>
        <p v-if="webControlStatus" class="settings-card__hint" role="status">{{ webControlStatus }}</p>
      </article>
      <article class="settings-card">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">连接</p>
            <h2>后端地址</h2>
          </div>
          <span class="settings-card__badge">{{ statusLabel }}</span>
        </div>

        <input
          v-model="draftAddress"
          class="settings-card__input"
          :placeholder="defaultAdapterAddress"
        />

        <div class="settings-card__actions">
          <button type="button" class="settings-card__button" @click="applyAddress">
            保存地址
          </button>
          <button type="button" class="settings-card__button" @click="connectAdapter">
            连接
          </button>
          <button
            type="button"
            class="settings-card__button settings-card__button--ghost"
            @click="disconnectAdapter"
          >
            断开
          </button>
        </div>

        <p class="settings-card__hint">
          只需要填写一个适配器地址，WS 和 HTTP 会在内部自动派生。
          {{ bridgeState.snapshot.connectionStatusMessage }}
        </p>
      </article>

      <article class="settings-card">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">语音输入</p>
            <h2>麦克风设备</h2>
          </div>
          <span class="settings-card__badge">
            {{ bridgeState.snapshot.micCapturing ? "capturing" : bridgeState.snapshot.microphoneStandby ? "standby" : "idle" }}
          </span>
        </div>

        <select
          v-model="microphoneDeviceId"
          class="settings-card__input action-preview__select"
          @change="applyMicrophoneDevice"
        >
          <option value="">系统默认麦克风</option>
          <option
            v-for="device in bridgeState.snapshot.microphoneDevices"
            :key="device.deviceId"
            :value="device.deviceId"
          >
            {{ device.label }}
          </option>
        </select>

        <div class="settings-card__actions">
          <button
            type="button"
            class="settings-card__button settings-card__button--ghost"
            @click="void refreshMicrophoneDevices()"
          >
            刷新设备
          </button>
        </div>
        <p v-if="microphoneDeviceStatus" class="settings-card__hint">
          {{ microphoneDeviceStatus }}
        </p>
      </article>

      <article class="settings-card">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">语音输出</p>
            <h2>播放音量</h2>
          </div>
          <span class="settings-card__badge">{{ speechVolumePercent }}%</span>
        </div>
        <label class="settings-slider">
          <span class="settings-card__hint">仅调整桌宠语音，不影响麦克风收音。</span>
          <input
            v-model.number="speechVolumePercent"
            class="settings-slider__input"
            type="range" min="0" max="100" step="1"
            aria-label="播放音量"
            @input="applySpeechVolume"
          />
        </label>
      </article>

        </div>
      </section>

      <section class="settings-section">
        <header class="settings-section__header">
          <p>02 / AVATAR</p>
          <div>
            <h2>模型选择与表现</h2>
            <span>选择桌宠使用 Live2D 或服务器上的 PMX 3D 模型。</span>
          </div>
        </header>
        <div class="settings-grid">
      <article class="settings-card settings-card--wide">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">渲染链路</p>
            <h2>当前模型类型</h2>
          </div>
          <span class="settings-card__badge">
            {{ avatarKind === "pmx" ? "PMX 3D" : "Live2D" }}
          </span>
        </div>

        <select
          v-model="avatarKind"
          class="settings-card__input action-preview__select"
          aria-label="模型类型"
          @change="saveAvatarSelection"
        >
          <option value="live2d">Live2D（使用适配器当前模型）</option>
          <option value="pmx">PMX 3D（使用服务器模型）</option>
        </select>

        <label v-if="avatarKind === 'pmx'" class="settings-card__field">
          <span>PMX 模型路径</span>
          <input
            v-model="pmxModelPath"
            class="settings-card__input"
            type="text"
            spellcheck="false"
            placeholder="/pmx_models/姬辰星-云篆/姬辰星-云篆.pmx"
            @change="saveAvatarSelection"
          />
        </label>

        <p class="settings-card__hint">
          PMX 路径可以填写服务器 HTTP URL，也可以填写相对于适配器静态资源地址的路径。
          切换后桌宠窗口会自动释放当前渲染器并加载新的模型。
        </p>
      </article>
      <article class="settings-card settings-card--wide">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">渲染表现</p>
            <h2>Live2D 画面与物理</h2>
          </div>
          <span class="settings-card__badge">
            x{{ formatScale(live2dPresentationSettings.renderDprCap) }}
          </span>
        </div>

        <div class="settings-slider">
          <div class="settings-slider__header">
            <div>
              <strong>渲染分辨率上限</strong>
              <p>数值越高越清晰，也会增加显卡负载。</p>
            </div>
            <span class="settings-slider__value">
              x{{ formatScale(live2dPresentationSettings.renderDprCap) }}
            </span>
          </div>
          <input
            v-model.number="live2dPresentationSettings.renderDprCap"
            class="settings-slider__input"
            type="range"
            :min="renderDprCapMin"
            :max="renderDprCapMax"
            :step="renderDprCapStep"
            @input="applyLive2dPresentationSettings"
          />
        </div>

        <div class="settings-slider">
          <div class="settings-slider__header">
            <div>
              <strong>模型水平位置</strong>
              <p>调整模型在窗口中的左右位置。</p>
            </div>
            <span class="settings-slider__value">{{ modelViewOffsetX.toFixed(2) }}</span>
          </div>
          <input
            v-model.number="modelViewOffsetX"
            class="settings-slider__input"
            type="range"
            :min="modelViewOffsetMin"
            :max="modelViewOffsetMax"
            step="0.05"
            aria-label="模型水平位置"
            @input="applyModelViewOffset"
          />
        </div>

        <div class="settings-slider">
          <div class="settings-slider__header">
            <div>
              <strong>模型垂直位置</strong>
              <p>调整模型在窗口中的上下位置。</p>
            </div>
            <span class="settings-slider__value">{{ modelViewOffsetY.toFixed(2) }}</span>
          </div>
          <input
            v-model.number="modelViewOffsetY"
            class="settings-slider__input"
            type="range"
            :min="modelViewOffsetMin"
            :max="modelViewOffsetMax"
            step="0.05"
            aria-label="模型垂直位置"
            @input="applyModelViewOffset"
          />
        </div>

        <div class="settings-slider">
          <div class="settings-slider__header">
            <div>
              <strong>物理响应强度</strong>
              <p>放大非语义姿态参数的 Cubism Physics 逐帧响应，不改变头身等主动作轴范围。</p>
            </div>
            <span class="settings-slider__value">
              x{{ formatScale(live2dPresentationSettings.physicsResponseScale) }}
            </span>
          </div>
          <input
            v-model.number="live2dPresentationSettings.physicsResponseScale"
            class="settings-slider__input"
            type="range"
            :min="physicsResponseMin"
            :max="physicsResponseMax"
            :step="physicsResponseStep"
            @input="applyLive2dPresentationSettings"
          />
        </div>

        <div class="settings-slider">
          <div class="settings-slider__header">
            <div>
              <strong>模型缩放</strong>
              <p>也可在模型上滚动鼠标滚轮调整；缩放只作用于模型画面。</p>
            </div>
            <span class="settings-slider__value">x{{ formatScale(modelViewScale) }}</span>
          </div>
          <input
            v-model.number="modelViewScale"
            class="settings-slider__input"
            type="range"
            :min="modelViewScaleMin"
            :max="modelViewScaleMax"
            step="0.05"
            aria-label="模型缩放"
            @input="applyModelViewScale"
          />
        </div>

        <div class="settings-card__actions">
          <button
            type="button"
            class="settings-card__button settings-card__button--ghost"
            @click="resetLive2dPresentationSettings"
          >
            重置渲染表现
          </button>
        </div>
      </article>

      <article class="settings-card">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">动作</p>
            <h2>默认待机动作</h2>
          </div>
          <span class="settings-card__badge">
            {{ live2dPresentationSettings.ambientMotionEnabled ? "enabled" : "disabled" }}
          </span>
        </div>

        <label class="settings-toggle">
          <input
            v-model="live2dPresentationSettings.ambientMotionEnabled"
            class="settings-toggle__input"
            type="checkbox"
            @change="applyLive2dPresentationSettings"
          />
          <span class="settings-toggle__control" aria-hidden="true"></span>
          <span class="settings-toggle__copy">
            控制 Live2D 的默认待机驱动。关闭后会停用自动待机动作、自动呼吸和自动眨眼，方便只观察对话触发的动作。
          </span>
        </label>

        <p class="settings-card__hint">
          关闭后仍然保留对话动作、动作预览、口型同步和手动触发的 motion。
        </p>
      </article>

      <article class="settings-card">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">动作强度</p>
            <h2>ModelEngine 表现倍率</h2>
          </div>
          <span class="settings-card__badge">
            x{{ formatScale(motionEngineSettings.motionIntensityScale) }}
          </span>
        </div>

        <div class="settings-slider">
          <div class="settings-slider__header">
            <div>
              <strong>全局动作强度</strong>
              <p>只对 expressive intent 生效，idle 不做放大。</p>
            </div>
            <span class="settings-slider__value">
              x{{ formatScale(motionEngineSettings.motionIntensityScale) }}
            </span>
          </div>
          <input
            v-model.number="motionEngineSettings.motionIntensityScale"
            class="settings-slider__input"
            type="range"
            :min="motionIntensityMin"
            :max="motionIntensityMax"
            :step="motionIntensityStep"
            @input="applyMotionEngineSettings"
          />
        </div>

        <div class="settings-card__actions">
          <button
            type="button"
            class="settings-card__button settings-card__button--ghost"
            @click="resetMotionEngineSettings"
          >
            重置为默认
          </button>
        </div>

        <p class="settings-card__hint">
          动作强度只由 ModelEngine 在语义轴编译阶段应用。
        </p>
      </article>
        </div>
      </section>

      <section class="settings-section">
        <header class="settings-section__header">
          <p>03 / INPUT</p>
          <div>
            <h2>对话输入</h2>
            <span>配置桌面上下文和按键说话。</span>
          </div>
        </header>
        <div class="settings-grid">
      <article class="settings-card">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">多模态</p>
            <h2>发送消息时附带桌面截图</h2>
          </div>
          <span class="settings-card__badge">
            {{ desktopScreenshotOnSendEnabled ? "enabled" : "disabled" }}
          </span>
        </div>

        <label class="settings-toggle">
          <input
            v-model="desktopScreenshotOnSendEnabled"
            class="settings-toggle__input"
            type="checkbox"
            @change="applyDesktopScreenshotOnSend"
          />
          <span class="settings-toggle__control" aria-hidden="true"></span>
          <span class="settings-toggle__copy">
            允许给文字和语音消息附带桌面截图。截图频率在 Web 控制台的「桌面视觉上下文」中设置。
          </span>
        </label>

        <p class="settings-card__hint">
          关闭后仍然可以正常聊天，只是不再自动把当前桌面作为上下文一并发送。
        </p>
      </article>

      <article class="settings-card">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">收音</p>
            <h2>按键说话模式</h2>
          </div>
          <span class="settings-card__badge">
            {{ pttModeEnabled ? "enabled" : "disabled" }}
          </span>
        </div>

        <label class="settings-toggle">
          <input
            v-model="pttModeEnabled"
            class="settings-toggle__input"
            type="checkbox"
            @change="applyPttModeEnabled"
          />
          <span class="settings-toggle__control" aria-hidden="true"></span>
          <span class="settings-toggle__copy">
            开启后默认闭麦，按住配置按键开始收音，松开按键停止收音；关闭后可使用常开/手动麦克风。
          </span>
        </label>

        <div class="settings-card__actions">
          <button
            type="button"
            class="settings-card__button settings-card__button--ghost"
            @click="startPttKeyCapture"
            @keydown="capturePttKey"
          >
            {{ pttKeyCaptureActive ? "按下任意键" : `当前按键：${pttKeyBinding.label}` }}
          </button>
        </div>

        <p class="settings-card__hint">
          {{ pttKeyStatus }}
        </p>
        <p
          v-if="pttModeEnabled && !bridgeState.snapshot.pttHookStatus.available"
          class="settings-card__hint"
        >
          全局按键不可用，当前会退回到桌宠窗口获得焦点时触发。
          {{ bridgeState.snapshot.pttHookStatus.reason }}
        </p>
        <p
          v-else-if="pttModeEnabled && bridgeState.snapshot.pttHookStatus.enabled"
          class="settings-card__hint"
        >
          全局按键钩子已启用。若全屏游戏仍无响应，通常是游戏以管理员权限运行或反作弊拦截了低级键盘钩子。
        </p>
        <div
          v-if="pttModeEnabled"
          class="settings-card__actions"
        >
          <button
            type="button"
            class="settings-card__button settings-card__button--ghost"
            @click="restartAsAdministrator"
          >
            以管理员身份重启
          </button>
        </div>
        <p
          v-if="administratorRestartStatus"
          class="settings-card__hint"
        >
          {{ administratorRestartStatus }}
        </p>
      </article>

        </div>
      </section>

      <section class="settings-section">
        <header class="settings-section__header">
          <p>04 / STATUS</p>
          <div>
            <h2>状态与工具</h2>
            <span>查看连接诊断，并打开历史、Web 控制面板和 Profile Editor。</span>
          </div>
        </header>
        <div class="settings-grid">
      <article class="settings-card">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">运行状态</p>
            <h2>{{ bridgeState.modelProjectionSnapshot.selectedModelName || "等待模型同步" }}</h2>
          </div>
          <span class="settings-card__badge">
            {{ bridgeState.modelProjectionSnapshot.lastUpdated ? "已同步" : "await-sync" }}
          </span>
        </div>

        <dl class="settings-card__meta">
          <div>
            <dt>内部 WS</dt>
            <dd>{{ bridgeState.snapshot.serverWsUrl || "等待后端下发" }}</dd>
          </div>
          <div>
            <dt>内部 HTTP</dt>
            <dd>{{ bridgeState.snapshot.httpBaseUrl || "等待后端下发" }}</dd>
          </div>
        </dl>
      </article>

      <article class="settings-card settings-card--wide">
        <div class="settings-card__header">
          <div>
            <p class="settings-card__eyebrow">最近消息</p>
            <h2>连接状态</h2>
          </div>
          <span class="settings-card__badge">
            {{ bridgeState.snapshot.connectionLabel }}
          </span>
        </div>

        <p class="settings-card__copy">{{ bridgeState.snapshot.stageMessage }}</p>

        <div class="settings-card__stack">
          <div>
            <span>最近输入</span>
            <strong>{{ bridgeState.snapshot.lastSentText || "暂无" }}</strong>
          </div>
          <div>
            <span>最近回复</span>
            <strong>{{ bridgeState.snapshot.lastAssistantText || "暂无" }}</strong>
          </div>
          <div>
            <span>最近转写</span>
            <strong>{{ bridgeState.snapshot.lastTranscription || "暂无" }}</strong>
          </div>
        </div>

        <label class="settings-toggle">
          <input
            :checked="bridgeState.windowState.subtitleVisible"
            class="settings-toggle__input"
            type="checkbox"
            @change="toggleSubtitleWindow"
          />
          <span class="settings-toggle__control" aria-hidden="true"></span>
          <span class="settings-toggle__copy">
            显示桌面字幕窗口。关闭后不会再显示独立字幕，但不会影响语音播放和回复内容。
          </span>
        </label>
        <button
          type="button"
          class="settings-card__button settings-card__button--ghost"
          @click="openWebControlPanel"
        >
          打开 Web 控制面板
        </button>
      </article>
        </div>
      </section>

      <section class="settings-section">
        <header class="settings-section__header">
          <p>05 / DEVICE</p>
          <div>
            <h2>外部设备</h2>
            <span>管理可选的桌面显示和硬件扩展。</span>
          </div>
        </header>
        <div class="settings-grid">
          <SpoutSettingsCard />
          <Esp32DisplaySettingsCard />
        </div>
      </section>

    </div>
  </DesktopWindowPanel>
</template>
