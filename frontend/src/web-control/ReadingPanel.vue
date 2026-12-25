<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";

type ActiveReading = {
  phase: "ready" | "running" | "paused" | "faulted" | "finished";
  session_id: string;
  revision: number;
  title: string;
  text: string;
  position: number;
  total: number;
  rendered: boolean;
  can_comment?: boolean;
  auto_advance: boolean;
  audience_only: boolean;
  judge_comments: boolean;
  activity?: string;
  waiting_for_audience?: boolean;
  hold_seconds: number;
  interaction_seconds: number;
  comment_status: string;
  comment: string;
  delivery_turn_id?: string | null;
  error: string | null;
  persistence_pending?: boolean;
  output_status: string;
  pending_position: number | null;
  display_url: string;
  display_editor_url?: string;
  display_backend: "obs" | "subtitle";
  obs_rendered?: boolean;
};
type ReadingView = ActiveReading | { phase: "empty" | "unavailable"; error?: string };
type ReadingCommand = "start" | "pause" | "previous" | "next" | "comment" | "end" | "retry_persistence";
type ReadingRhythm = Pick<ActiveReading, "auto_advance" | "audience_only" | "judge_comments" | "hold_seconds" | "interaction_seconds">;

const props = defineProps<{ platformId: string }>();
const view = ref<ReadingView>();
const current = computed(() => view.value && "session_id" in view.value ? view.value : null);
const title = ref("");
const text = ref("");
const passages = ref<string[]>([]);
const auto = ref(false);
const audienceOnly = ref(false);
const judgeComments = ref(false);
const expanded = ref(false);
const hold = ref(25);
const gap = ref(3);
const displayBackend = ref<ActiveReading["display_backend"]>("obs");
const busy = ref(false);
const error = ref("");
const notice = ref("");
const urlInput = ref<HTMLInputElement>();
const phaseLabels: Record<ActiveReading["phase"], string> = {
  ready: "待开始", running: "共读中", paused: "已暂停", faulted: "异常暂停", finished: "已结束",
};
const commentLabels: Record<string, string> = {
  pending: "等待评论", generating: "评估、生成或播放中", played: "播放完成",
  silent: "本段保持安静", rejected: "目标不可用", failed: "失败", unknown: "结果待确认",
};
const outputLabels: Record<string, string> = {
  ready: "角色空闲", busy: "角色忙碌", presentation_offline: "桌面端离线",
  commentary_target_unavailable: "角色暂不支持共读",
  presentation_session_mismatch: "当前角色与桌面端会话不一致",
};
const activityLabels: Record<string, string> = {
  audience: "等待观众活动 · 已留书签",
  conversation: "正在闲聊 · 已留书签", discussion: "正在聊这一段",
  reading: "阅读中",
  muted: "主动对话已静默 · 对桌宠说“可以说话了”可恢复",
};
const locked = computed(() => !props.platformId || busy.value || !view.value || view.value.phase === "unavailable");
let generation = 0;
let subscription: string | undefined;

function bridge() {
  const result = window.AstrBotPluginView;
  if (!result) throw new Error("请从 AG99live 控制台打开共读。");
  return result;
}

function applyView(next: ReadingView) {
  if ("session_id" in next) {
    const previous = current.value;
    if (previous && next.revision < previous.revision) return;
    const sameSession = previous?.session_id === next.session_id;
    if (!sameSession || auto.value === previous?.auto_advance) auto.value = next.auto_advance;
    if (!sameSession || audienceOnly.value === previous?.audience_only) audienceOnly.value = next.audience_only;
    if (!sameSession || judgeComments.value === previous?.judge_comments) judgeComments.value = next.judge_comments;
    if (!sameSession || hold.value === previous?.hold_seconds) hold.value = next.hold_seconds;
    if (!sameSession || gap.value === previous?.interaction_seconds) gap.value = next.interaction_seconds;
    if (!sameSession || displayBackend.value === previous?.display_backend) {
      displayBackend.value = next.display_backend || "obs";
    }
  }
  view.value = next;
}

function disconnect() {
  generation += 1;
  if (subscription) {
    void window.AstrBotPluginView?.unsubscribeSSE(subscription).catch(() => {});
    subscription = undefined;
  }
}

async function refresh() {
  disconnect();
  const platform = props.platformId;
  if (!platform || !expanded.value || document.hidden) return;
  const attempt = generation;
  error.value = "";
  try {
    const api = bridge();
    await api.ready();
    const params = { platform_id: platform };
    const initial = await api.apiGet<ReadingView>("control/reading/state", params);
    if (attempt !== generation) return;
    applyView(initial);
    if (initial.phase === "unavailable") return;
    const id = await api.subscribeSSE("control/reading/events", {
      onMessage: (event) => {
        if (attempt !== generation) return;
        const state = event.parsed;
        if (!state || typeof state !== "object" || !("phase" in state) || typeof state.phase !== "string") {
          error.value = "共读状态无法读取，请刷新。";
          return;
        }
        applyView(state as ReadingView);
      },
      onError: () => { if (attempt === generation) error.value = "状态连接已断开，请刷新。"; },
      onClose: () => { if (attempt === generation) error.value = "状态连接已断开，请刷新。"; },
    }, params);
    if (attempt !== generation) await api.unsubscribeSSE(id);
    else subscription = id;
  } catch (reason) {
    if (attempt === generation) error.value = reason instanceof Error ? reason.message : String(reason);
  }
}

function toggle(event: Event) {
  if (event.target instanceof HTMLDetailsElement) expanded.value = event.target.open;
}
function syncSubscription() {
  if (!expanded.value || document.hidden) disconnect();
  else void refresh();
}
document.addEventListener("visibilitychange", syncSubscription);
watch(expanded, syncSubscription);
watch(() => props.platformId, () => {
  view.value = undefined;
  title.value = "";
  text.value = "";
  passages.value = [];
  notice.value = "";
  void refresh();
}, { immediate: true });
watch(text, () => { passages.value = []; });
onBeforeUnmount(() => {
  document.removeEventListener("visibilitychange", syncSubscription);
  disconnect();
});

async function perform<T>(endpoint: string, data: object): Promise<T | undefined> {
  if (locked.value) return;
  const attempt = generation;
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    const result = await bridge().apiPost<T>(endpoint, { platform_id: props.platformId, ...data });
    return attempt === generation ? result : undefined;
  } catch (reason) {
    if (attempt === generation) error.value = reason instanceof Error ? reason.message : String(reason);
  } finally {
    busy.value = false;
  }
}

async function importFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  try {
    if (file.size > 256_000) throw new Error("文件太长，请分成几篇材料。");
    text.value = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
    if (!title.value) title.value = file.name.replace(/\.[^.]+$/, "");
    if (text.value.length > 64_000) throw new Error("共读原文最多 64000 个字符。");
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : "无法读取 UTF-8 文本。";
  } finally {
    input.value = "";
  }
}

async function preview() {
  const result = await perform<{ passages: string[] }>("control/reading/preview", { text: text.value });
  if (result) passages.value = result.passages;
}

async function save() {
  const next = await perform<ReadingView>("control/reading/material", {
    title: title.value, passages: [...passages.value],
    session_id: current.value?.session_id, revision: current.value?.revision,
  });
  if (next) {
    applyView(next);
    notice.value = "已保存共读材料。";
  }
}

async function command(action: ReadingCommand) {
  const session = current.value;
  if (!session) return;
  const rhythm: Partial<ReadingRhythm> = {};
  if (action === "start") {
    if (auto.value !== session.auto_advance) rhythm.auto_advance = auto.value;
    if (audienceOnly.value !== session.audience_only) rhythm.audience_only = audienceOnly.value;
    if (judgeComments.value !== session.judge_comments) rhythm.judge_comments = judgeComments.value;
    if (hold.value !== session.hold_seconds) rhythm.hold_seconds = hold.value;
    if (gap.value !== session.interaction_seconds) rhythm.interaction_seconds = gap.value;
  }
  const next = await perform<ReadingView>("control/reading/command", {
    session_id: session.session_id, revision: session.revision, action,
    ...rhythm,
    ...(action === "start" && displayBackend.value !== session.display_backend
      ? { display_backend: displayBackend.value }
      : {}),
  });
  if (next) applyView(next);
}

async function copyUrl() {
  const url = current.value?.display_url;
  if (!url) return;
  try {
    await navigator.clipboard.writeText(url);
    notice.value = "已复制共读展示地址。";
  } catch {
    urlInput.value?.select();
    notice.value = "按 Ctrl+C 复制选中的地址。";
  }
}
</script>

<template>
  <details class="web-control-feature__settings" @toggle.self="toggle">
    <summary>材料、阅读进度与评论</summary>
  <div class="reading-panel">
    <div class="reading-row">
      <button type="button" :disabled="!platformId || busy" @click="refresh">刷新</button>
      <span v-if="current">{{ phaseLabels[current.phase] }} · {{ outputLabels[current.output_status] || current.output_status }}</span>
    </div>
    <p v-if="error || view?.phase === 'unavailable'" role="alert" class="reading-error">{{ error || view?.error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="!platformId">请先选择角色。</p>
    <template v-else-if="view?.phase !== 'unavailable'">
      <details :open="!current">
        <summary>共读材料</summary>
        <label>标题<input v-model="title" maxlength="200" :disabled="locked"></label>
        <label>原文<textarea v-model="text" rows="6" maxlength="64000" :disabled="locked"></textarea></label>
        <div class="reading-row">
          <label class="reading-file">导入 TXT / Markdown<input type="file" accept=".txt,.md,.markdown" :disabled="locked" @change="importFile"></label>
          <button type="button" :disabled="locked || !text.trim()" @click="preview">预览分段</button>
          <button type="button" :disabled="locked || !title.trim() || !passages.length || current?.phase === 'running' || current?.persistence_pending" @click="save">保存材料</button>
        </div>
        <ol v-if="passages.length" class="reading-passages">
          <li v-for="(_, index) in passages" :key="index">
            <textarea v-model="passages[index]" :aria-label="`第 ${index + 1} 段`" rows="3" maxlength="400" :disabled="locked"></textarea>
          </li>
        </ol>
      </details>
      <section v-if="current" class="reading-current">
        <div class="reading-row reading-header">
          <h2>{{ current.title }}</h2>
          <span>{{ current.position }} / {{ current.total }}</span>
        </div>
        <p class="reading-original">{{ current.text }}</p>
        <p v-if="current.comment" class="reading-comment">{{ current.comment }}</p>
        <p role="status">{{ activityLabels[current.activity || ""] || (current.phase === "running" ? "当前段落已发布" : phaseLabels[current.phase]) }}<template v-if="current.comment_status !== 'pending'"> · {{ commentLabels[current.comment_status] || current.comment_status }}</template></p>
        <p v-if="current.pending_position">本轮结束后切到第 {{ current.pending_position }} 段。</p>
        <p v-if="current.error" class="reading-error" role="alert">{{ current.error === "playback_receipt_unconfirmed" ? "播放回执缺失，本轮结果待确认。" : current.error }}</p>
        <p v-if="current.comment_status === 'unknown' && current.delivery_turn_id">播放轮次 <code>{{ current.delivery_turn_id }}</code></p>
        <label>{{ current.display_backend === "subtitle" ? "字幕页地址（可直接用浏览器打开）" : "OBS / 字幕共读地址" }}
          <div class="reading-row">
            <input ref="urlInput" :value="current.display_url" readonly @focus="urlInput?.select()">
            <button type="button" :disabled="!current.display_url" @click="copyUrl">复制</button>
          </div>
        </label>
        <div class="reading-row reading-options">
          <label>展示方式
            <select v-model="displayBackend" :disabled="locked">
              <option value="obs">OBS 浏览器源</option>
              <option value="subtitle">直接浏览器字幕页</option>
            </select>
          </label>
          <a
            v-if="current.display_editor_url"
            :href="current.display_editor_url"
            target="_blank"
            rel="noopener"
          >调整字幕字号、宽度和高度</a>
        </div>
        <p class="reading-help">两种方式使用同一个共读地址；选择只记录当前展示方式，阅读节奏不依赖 OBS 展示回执。</p>
        <div class="reading-row reading-options">
          <label><input v-model="auto" type="checkbox" :disabled="locked"> 自动共读</label>
          <label><input v-model="audienceOnly" type="checkbox" :disabled="locked || !auto"> 仅有直播观众活动时自动共读</label>
          <label><input v-model="judgeComments" type="checkbox" :disabled="locked || !auto"> 自动评论前请模型判断是否值得说</label>
          <label>最短阅读时间 <input v-model.number="hold" type="number" min="5" max="300" :disabled="locked"> 秒</label>
          <label>互动窗口 <input v-model.number="gap" type="number" min="1" max="30" :disabled="locked"> 秒</label>
        </div>
        <p v-if="auto && judgeComments" class="reading-help">使用当前会话的聊天模型额外判断一次。判断失败时停在当前段，手动评论不经过此判断。</p>
        <p v-if="['unknown', 'failed', 'rejected'].includes(current.comment_status)" class="reading-help">本段不会自动重播或翻页。请先点“继续”，再手动评论，或直接切换段落。</p>
        <div v-if="current.persistence_pending" class="reading-row">
          <p class="reading-error" role="alert">共读结果待保存。</p>
          <button type="button" :disabled="locked" @click="command('retry_persistence')">重试保存</button>
        </div>
        <div v-else class="reading-row">
          <button type="button" :disabled="locked || current.phase === 'finished'" @click="command('start')">{{ current.phase === "running" ? "应用节奏" : current.phase === "ready" ? "开始" : "继续" }}</button>
          <button type="button" :disabled="locked || current.phase !== 'running'" @click="command('pause')">暂停</button>
          <button type="button" :disabled="locked || (current.pending_position ?? current.position) <= 1" @click="command('previous')">上一段</button>
          <button type="button" :disabled="locked || (current.pending_position ?? current.position) >= current.total" @click="command('next')">下一段</button>
          <button type="button" :disabled="locked || !(current.can_comment ?? current.rendered) || current.output_status !== 'ready' || current.phase !== 'running' || current.comment_status === 'generating' || current.pending_position !== null" @click="command('comment')">{{ current.comment_status === "pending" ? "评论当前段" : "再评论一次" }}</button>
          <button type="button" :disabled="locked || current.phase === 'finished'" @click="command('end')">结束</button>
        </div>
      </section>
    </template>
  </div>
  </details>
</template>

<style scoped>
.reading-panel, .reading-current { display: grid; gap: 12px; min-width: 0; margin-top: 12px; }
.reading-panel details[open] { display: grid; gap: 12px; }
.reading-panel :is(input:not([type="checkbox"]), textarea, select, button) { font: inherit; color: inherit; background: #151b1e; border: 1px solid #47554f; border-radius: 5px; padding: 7px 10px; box-sizing: border-box; }
.reading-panel button:enabled { cursor: pointer; color: #152c23; background: #b9d7c9; }
.reading-panel button:disabled { opacity: .55; }
.reading-panel a { color: #b9d7c9; }
.reading-panel summary { margin-bottom: 12px; cursor: pointer; }
.reading-panel label { display: grid; gap: 6px; }
.reading-panel input:not([type="checkbox"]), .reading-panel textarea { width: 100%; }
.reading-panel select { min-width: 180px; }
.reading-help { margin: 0; color: #b9b1cc; font-size: 13px; line-height: 1.5; }
.reading-panel textarea { resize: vertical; }
.reading-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.reading-row > input { flex: 1 1 260px; }
.reading-panel p, .reading-header h2 { margin: 0; }
.reading-header { justify-content: space-between; }
.reading-current { border-top: 1px solid var(--control-border, #47504c); padding-top: 16px; }
.reading-original { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.7; }
.reading-comment { border-inline-start: 2px solid currentColor; padding-inline-start: 10px; }
.reading-options label { display: flex; align-items: center; }
.reading-options input[type="number"] { width: 72px; }
.reading-passages { max-height: 24rem; overflow: auto; padding-inline-start: 24px; }
.reading-error { color: var(--control-danger, #f4ac92); }
</style>
