<script setup lang="ts">
import { computed, onMounted } from "vue";
import type {
  DesktopMotionPlaybackRecord,
  DesktopMotionTuningEffectiveExample,
  DesktopMotionTuningSample,
  DesktopMotionTuningSamplesStatus,
} from "../types/desktop.js";
import type {
  SemanticMotionIntent,
  SemanticParameterPlan,
} from "../types/protocol.js";
import type { CompiledSemanticMotion } from "../types/compiledSemanticMotion.js";
import type { SemanticAxisProfile } from "../types/semantic-axis-profile.js";
import {
  buildMotionDiagnosticLines,
} from "../web-control/motionTuningDiagnostics.js";
import { useMotionTuningDraft } from "../web-control/useMotionTuningDraft.js";
import { useMotionTuningSources } from "../web-control/useMotionTuningSources.js";

const props = defineProps<{
  semanticProfile: SemanticAxisProfile | null;
  motionPlaybackRecords: readonly DesktopMotionPlaybackRecord[];
  motionTuningSamples: readonly DesktopMotionTuningSample[];
  motionTuningSamplesStatus: DesktopMotionTuningSamplesStatus;
  effectiveExamples: readonly DesktopMotionTuningEffectiveExample[];
}>();
const emit = defineEmits<{
  requestMotionTuningSamplesSync: [];
  previewSemanticMotionIntent: [intent: SemanticMotionIntent];
  previewRecordedParameterPlan: [
    plan: SemanticParameterPlan,
    semanticMotion: CompiledSemanticMotion,
    assistantText: string,
  ];
  saveMotionTuningSample: [sample: DesktopMotionTuningSample];
  deleteMotionTuningSample: [sampleId: string];
}>();

const {
  activeSourceTab,
  currentProfile,
  effectiveExampleCoverage,
  formatAxisList,
  formatRecordTime,
  historyDraftSources,
  llmReferenceSampleCount,
  promptAxes,
  recentSemanticRecords,
  savedDraftSources,
  llmReferenceEntries,
  selectedDraftSource,
  selectedMotionDiagnosticLines,
  selectedRecordId,
  selectedReferenceId,
} = useMotionTuningSources({
  semanticProfile: computed(() => props.semanticProfile),
  motionPlaybackRecords: computed(() => props.motionPlaybackRecords),
  motionTuningSamples: computed(() => props.motionTuningSamples),
  effectiveExamples: computed(() => props.effectiveExamples),
});
const {
  draftAxes,
  emotionLabelText,
  enabledForLlmReference,
  feedbackText,
  playAdjustedIntent,
  playRecordedPlan,
  playStatusText,
  saveSample,
  saveStatusText,
  tagsText,
  toggleDraftSourceReference,
  updateAxisValue,
  deleteSample,
} = useMotionTuningDraft({
  currentProfile,
  promptAxes,
  selectedDraftSource,
  callbacks: {
    previewSemanticMotionIntent: (intent) => emit("previewSemanticMotionIntent", intent),
    previewRecordedParameterPlan: (plan, semanticMotion, assistantText) =>
      emit("previewRecordedParameterPlan", plan, semanticMotion, assistantText),
    saveMotionTuningSample: (sample) => emit("saveMotionTuningSample", sample),
    deleteMotionTuningSample: (sampleId) => emit("deleteMotionTuningSample", sampleId),
  },
});
const motionTuningLoadError = computed(() => props.motionTuningSamplesStatus.loadError.trim());
const motionTuningRootError = computed(() => props.motionTuningSamplesStatus.rootError.trim());
const motionTuningDiagnostics = computed(() => props.motionTuningSamplesStatus.diagnostics);

onMounted(() => {
  emit("requestMotionTuningSamplesSync");
});
</script>

<template>
  <article class="settings-card settings-card--wide motion-tuning">
    <div class="settings-card__header">
      <div>
        <p class="settings-card__eyebrow">历史动作微调</p>
        <h2>最近 20 次动作控制参数样本</h2>
      </div>
      <span class="settings-card__badge">
        {{ recentSemanticRecords.length }} recent / {{ llmReferenceSampleCount }} LLM refs
      </span>
    </div>

    <p class="settings-card__copy">
      选择最近一次真实播放过的动作，手动微调 primary / hint 轴及其绑定参数，点击播放观察 Live2D 效果。
      保存后的样本可以作为 few-shot 参考同步给后端大模型，用来约束后续动作生成风格。
      下方覆盖状态基于空输入的静态预览；每一轮实际注入的样例会按用户输入动态选择。
    </p>

    <details v-if="llmReferenceEntries.length" class="motion-tuning__details">
      <summary>Few-shot 静态预览</summary>
      <div class="motion-tuning__coverage-grid">
        <div
          v-for="item in effectiveExampleCoverage"
          :key="item.label"
          class="motion-tuning__coverage-item"
          :data-covered="item.covered"
        >
          <strong>{{ item.label }}</strong>
          <small>{{ item.covered ? item.source : "missing" }}</small>
        </div>
      </div>
    </details>

    <p v-if="motionTuningRootError" class="history-empty">
      后端 runtime cache 根状态异常：{{ motionTuningRootError }}
    </p>

    <p v-else-if="motionTuningLoadError" class="history-empty">
      后端动作调参样本池加载失败：{{ motionTuningLoadError }}
    </p>

    <ul v-else-if="motionTuningDiagnostics.length" class="motion-tuning__sample-list">
      <li
        v-for="diagnostic in motionTuningDiagnostics"
        :key="diagnostic"
        class="motion-tuning__sample-item"
      >
        <div>
          <strong>few-shot 预览诊断</strong>
          <p>{{ diagnostic }}</p>
        </div>
      </li>
    </ul>

    <template v-if="historyDraftSources.length || (currentProfile && savedDraftSources.length)">
      <div class="motion-tuning__layout">
        <aside class="motion-tuning__records">
          <div class="motion-tuning__tabs" role="tablist" aria-label="动作样本来源">
            <button
              type="button"
              class="motion-tuning__tab"
              :data-active="activeSourceTab === 'history'"
              @click="activeSourceTab = 'history'"
            >
              历史动作 {{ historyDraftSources.length }}
            </button>
            <button
              type="button"
              class="motion-tuning__tab"
              :data-active="activeSourceTab === 'saved'"
              @click="activeSourceTab = 'saved'"
            >
              已保存 {{ savedDraftSources.length }}
            </button>
          </div>
          <template v-if="activeSourceTab === 'history'">
            <button
              v-for="source in historyDraftSources"
              :key="source.id"
              type="button"
              class="profile-editor__axis-button"
              :data-selected="source.id === selectedDraftSource?.id"
              @click="selectedRecordId = source.id"
            >
              <strong>{{ source.emotionLabel }}</strong>
              <span>{{ source.mode }} · {{ formatRecordTime(source) }}</span>
              <small>{{ source.assistantText }}</small>
              <small
                v-if="source.record"
                class="motion-tuning__diagnostic-chip"
              >
                {{ buildMotionDiagnosticLines(source).slice(0, 3).join(" · ") || "暂无诊断" }}
              </small>
            </button>
          </template>
          <template v-else>
            <button
              v-for="source in savedDraftSources"
              :key="source.id"
              type="button"
              class="profile-editor__axis-button"
              :data-selected="source.id === selectedDraftSource?.id"
              @click="selectedReferenceId = source.id"
            >
              <strong>{{ source.emotionLabel }}</strong>
              <span>{{ source.sourceLabel }}</span>
              <small>{{ formatAxisList(source.axes) || "暂无语义轴映射" }}</small>
            </button>
          </template>
        </aside>

        <section class="motion-tuning__editor">
          <div v-if="selectedDraftSource" class="motion-tuning__source-header">
            <div>
              <strong>{{ selectedDraftSource.emotionLabel }}</strong>
              <p>{{ selectedDraftSource.assistantText || selectedDraftSource.sourceLabel }}</p>
            </div>
            <div class="motion-tuning__sample-actions">
              <span class="settings-card__badge">{{ selectedDraftSource.sourceLabel }}</span>
              <label
                v-if="selectedDraftSource.sample"
                class="profile-editor__toggle"
              >
                <input
                  type="checkbox"
                  :checked="Boolean(selectedDraftSource.sample.enabledForLlmReference)"
                  @change="toggleDraftSourceReference(selectedDraftSource, $event)"
                />
                <span>LLM 参考</span>
              </label>
              <button
                v-if="selectedDraftSource.sample"
                type="button"
                class="settings-card__button settings-card__button--ghost"
                @click="deleteSample(selectedDraftSource.sample.id)"
              >
                删除
              </button>
            </div>
          </div>
          <details
            v-if="selectedDraftSource?.record && selectedMotionDiagnosticLines.length"
            class="motion-tuning__details motion-tuning__diagnostics"
          >
            <summary>动作诊断</summary>
            <ul>
              <li
                v-for="line in selectedMotionDiagnosticLines"
                :key="line"
              >
                {{ line }}
              </li>
            </ul>
          </details>
          <p
            v-if="selectedDraftSource?.motionKind === 'sequence' && !selectedDraftSource.error"
            class="history-empty"
          >
            这是保留原始 motion_steps 的序列样本。可以回放、保存和作为 Prompt 参考，但不会被压缩成单个姿态轴。
          </p>

          <div
            v-if="selectedDraftSource?.motionKind === 'pose' && !selectedDraftSource.error"
            class="motion-tuning__axis-grid"
          >
            <label
              v-for="axis in promptAxes"
              :key="axis.id"
              class="action-preview__field"
            >
              <span>{{ axis.label }} / {{ axis.id }} · {{ axis.control_role }}</span>
              <input
                :value="draftAxes[axis.id] ?? axis.neutral"
                class="settings-card__input"
                type="range"
                :min="axis.value_range[0]"
                :max="axis.value_range[1]"
                step="0.1"
                @input="updateAxisValue(axis, $event)"
              />
              <input
                :value="draftAxes[axis.id] ?? axis.neutral"
                class="settings-card__input"
                type="number"
                :min="axis.value_range[0]"
                :max="axis.value_range[1]"
                step="0.1"
                @input="updateAxisValue(axis, $event)"
              />
            </label>
          </div>

          <p v-if="selectedDraftSource?.error" class="history-empty">
            当前记录仅支持原始重放：{{ selectedDraftSource.error }}
          </p>

          <label
            v-if="!selectedDraftSource?.error"
            class="action-preview__field profile-editor__field--full"
          >
            <span>Emotion label / 表情标签</span>
            <input
              v-model="emotionLabelText"
              class="settings-card__input"
              maxlength="80"
              placeholder="例如：happy, confused, wink, shy"
            />
          </label>

          <label
            v-if="selectedDraftSource?.motionKind === 'pose' && !selectedDraftSource.error"
            class="action-preview__field profile-editor__field--full"
          >
            <span>样本说明 / 调参反馈</span>
            <textarea
              v-model="feedbackText"
              class="motion-tuning__textarea"
              placeholder="例如：开心时嘴角更明显，头部只轻微上扬，避免眼睛过大。"
            />
          </label>

          <label v-if="!selectedDraftSource?.error" class="action-preview__field">
            <span>标签</span>
            <input
              v-model="tagsText"
              class="settings-card__input"
              placeholder="joy, subtle, smile"
            />
          </label>

          <label v-if="!selectedDraftSource?.error" class="settings-toggle">
            <input
              v-model="enabledForLlmReference"
              class="settings-toggle__input"
              type="checkbox"
            />
            <span class="settings-toggle__control" aria-hidden="true"></span>
            <span class="settings-toggle__copy">
              保存后作为例子提供给大模型参考
            </span>
          </label>

          <div class="settings-card__actions">
            <button
              v-if="selectedDraftSource?.record"
              type="button"
              class="settings-card__button settings-card__button--ghost"
              @click="playRecordedPlan"
            >
              播放原始记录
            </button>
            <button
              v-if="selectedDraftSource?.motionKind === 'pose' && !selectedDraftSource.error"
              type="button"
              class="settings-card__button"
              @click="playAdjustedIntent"
            >
              播放手调效果
            </button>
            <button
              v-if="!selectedDraftSource?.error"
              type="button"
              class="settings-card__button"
              @click="saveSample"
            >
              保存样本
            </button>
            <span>{{ playStatusText || saveStatusText }}</span>
          </div>
        </section>
      </div>
    </template>

    <p v-else class="history-empty">
      还没有可微调的动作参考。完成一次对话动作播放，或等待模型同步扫描表情后，这里会显示可编辑样本。
    </p>

  </article>
</template>

<style scoped>
.motion-tuning__layout {
  display: grid;
  grid-template-columns: minmax(220px, 0.8fr) minmax(0, 1.5fr);
  gap: 16px;
}

.motion-tuning__records,
.motion-tuning__editor,
.motion-tuning__axis-grid {
  display: grid;
  gap: 12px;
}

.motion-tuning__axis-grid {
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
}

.motion-tuning__source-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 12px;
  border: 1px solid rgba(148, 163, 184, 0.25);
  border-radius: 12px;
  background: rgba(148, 163, 184, 0.06);
}

.motion-tuning__sample-list {
  display: grid;
  gap: 10px;
  padding: 0;
  list-style: none;
}

.motion-tuning__sample-item {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 12px;
  align-items: center;
  padding: 12px;
  border: 1px solid rgba(148, 163, 184, 0.25);
  border-radius: 12px;
}

.motion-tuning__sample-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}

.motion-tuning__tabs {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin: 12px 0;
}

.motion-tuning__tab {
  border: 1px solid rgba(148, 163, 184, 0.28);
  background: rgba(148, 163, 184, 0.08);
  color: inherit;
  border-radius: 8px;
  padding: 8px 12px;
  cursor: pointer;
}

.motion-tuning__tab[data-active="true"] {
  border-color: rgba(59, 130, 246, 0.45);
  background: rgba(59, 130, 246, 0.12);
}

.motion-tuning__coverage-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px;
  margin: 12px 0;
}

.motion-tuning__coverage-item,
.motion-tuning__sample-group {
  padding: 10px 12px;
  border: 1px solid rgba(148, 163, 184, 0.25);
  border-radius: 12px;
}

.motion-tuning__coverage-item[data-covered="true"] {
  border-color: rgba(34, 197, 94, 0.35);
}

.motion-tuning__diagnostic-chip {
  color: rgba(71, 85, 105, 0.86);
  font-size: 11px;
  line-height: 1.45;
}

.motion-tuning__diagnostics ul {
  display: grid;
  gap: 6px;
  margin: 10px 0 0;
  padding-left: 18px;
  color: rgba(51, 65, 85, 0.92);
  font-size: 12px;
}

.motion-tuning__sample-group {
  background: rgba(148, 163, 184, 0.08);
}

@media (max-width: 820px) {
  .motion-tuning__layout {
    grid-template-columns: 1fr;
  }
}
</style>
