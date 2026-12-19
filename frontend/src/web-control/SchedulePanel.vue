<script setup lang="ts">
import { computed, ref, watch } from "vue";

type Schedule = {
  id: string;
  title: string;
  text: string;
  action: "remind" | "context" | "both";
  enabled: boolean;
  repeat: "once" | "interval";
  at?: string;
  start_at?: string;
  every?: number;
  unit?: "minute" | "hour" | "day" | "week" | "month" | "year";
  weekdays?: number[];
};

const props = defineProps<{
  platformId: string;
  active: boolean;
  refreshKey: number;
  apiGet: (path: string, params?: Record<string, string | number | boolean>) => Promise<unknown>;
  apiPost: (path: string, body: unknown) => Promise<unknown>;
}>();

const weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const units: Array<{ value: Schedule["unit"]; label: string }> = [
  { value: "minute", label: "分钟" },
  { value: "hour", label: "小时" },
  { value: "day", label: "天" },
  { value: "week", label: "周" },
  { value: "month", label: "月" },
  { value: "year", label: "年" },
];
const schedules = ref<Schedule[]>([]);
const loading = ref(false);
const saving = ref(false);
const pendingTest = ref("");
const error = ref("");
const notice = ref("");
const savedSnapshot = ref("[]");
let revision = 0;

const dirty = computed(
  () => JSON.stringify(schedules.value) !== savedSnapshot.value,
);

function localDateTime(value: Date): string {
  const local = new Date(value.getTime() - value.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 16);
}

function nextHour(): string {
  const value = new Date();
  value.setHours(value.getHours() + 1, 0, 0, 0);
  return localDateTime(value);
}

function createSchedule(): Schedule {
  const start = nextHour();
  return {
    id: crypto.randomUUID(),
    title: "",
    text: "",
    action: "context",
    enabled: true,
    repeat: "once",
    at: start,
    start_at: start,
    every: 1,
    unit: "day",
    weekdays: [new Date().getDay() === 0 ? 6 : new Date().getDay() - 1],
  };
}

function copySchedules(values: Schedule[]): Schedule[] {
  return values.map((item) => ({
    ...item,
    weekdays: item.weekdays ? [...item.weekdays] : undefined,
  }));
}

function scheduleError(cause: unknown): string {
  const code = cause instanceof Error ? cause.message : String(cause);
  const messages: Record<string, string> = {
    schedule_action_invalid: "请选择有效的触发方式。",
    schedule_context_required: "情境内容不能为空。",
    schedule_id_duplicate: "日程标识重复，请删除重复项后重试。",
    schedule_interval_invalid: "重复间隔必须是 1 到 999 的整数。",
    schedule_list_invalid: "日程数量超出限制或配置格式无效。",
    schedule_time_invalid: "时间格式无效，请重新选择时间。",
    schedule_title_invalid: "请填写不超过 100 个字符的事项名称。",
    schedule_unit_invalid: "请选择有效的时间单位。",
    schedule_weekdays_invalid: "按周重复时至少选择一个星期。",
    schedule_save_failed: "保存失败，请检查 Adapter 状态后重试。",
    schedule_test_failed: "测试触发失败。",
    feature_message_not_accepted: "提醒未进入对话队列，请检查桌面连接状态。",
    feature_unavailable: "日程运行时尚未启动。",
    schedule_not_found: "该日程已被删除，请刷新后重试。",
  };
  return messages[code] ?? code;
}

async function load(): Promise<void> {
  const current = ++revision;
  const platformId = props.platformId;
  if (!props.active || !platformId || document.hidden) {
    loading.value = false;
    return;
  }
  loading.value = true;
  error.value = "";
  try {
    const response = await props.apiGet("control/features/schedules", {
      platform_id: platformId,
    }) as { platform_id?: string; schedules?: Schedule[] };
    if (
      current !== revision
      || props.platformId !== platformId
      || response.platform_id !== platformId
      || !Array.isArray(response.schedules)
    ) {
      return;
    }
    schedules.value = copySchedules(response.schedules);
    savedSnapshot.value = JSON.stringify(schedules.value);
  } catch (cause) {
    if (current === revision) error.value = scheduleError(cause);
  } finally {
    if (current === revision) loading.value = false;
  }
}

async function save(): Promise<void> {
  if (saving.value || !props.platformId) return;
  saving.value = true;
  error.value = "";
  notice.value = "";
  try {
    const response = await props.apiPost("control/features/schedules", {
      platform_id: props.platformId,
      schedules: schedules.value,
    }) as { schedules?: Schedule[] };
    if (Array.isArray(response.schedules)) {
      schedules.value = copySchedules(response.schedules);
      savedSnapshot.value = JSON.stringify(schedules.value);
    } else {
      savedSnapshot.value = JSON.stringify(schedules.value);
    }
    notice.value = "日程配置已保存。";
  } catch (cause) {
    error.value = scheduleError(cause);
  } finally {
    saving.value = false;
  }
}

async function test(item: Schedule): Promise<void> {
  if (pendingTest.value || !props.platformId) return;
  pendingTest.value = item.id;
  error.value = "";
  notice.value = "";
  try {
    const response = await props.apiPost("control/features/schedules/test", {
      platform_id: props.platformId,
      schedule_id: item.id,
    }) as {
      result?: { context_queued?: boolean; reminder_queued?: boolean };
    };
    const result = response.result;
    if (result?.context_queued && result.reminder_queued) {
      notice.value = "提醒已排队，情境会附加到下一次用户输入。";
    } else if (result?.context_queued) {
      notice.value = "情境已排队，会附加到下一次用户输入。";
    } else {
      notice.value = "日程提醒已进入对话队列。";
    }
  } catch (cause) {
    error.value = scheduleError(cause);
  } finally {
    pendingTest.value = "";
  }
}

function toggleWeekday(item: Schedule, weekday: number): void {
  const selected = new Set(item.weekdays ?? []);
  if (selected.has(weekday)) selected.delete(weekday);
  else selected.add(weekday);
  item.weekdays = [...selected].sort((left, right) => left - right);
}

watch(
  () => [props.active, props.platformId, props.refreshKey] as const,
  (current, previous) => {
    if (previous && current[1] !== previous[1]) {
      schedules.value = [];
      savedSnapshot.value = "[]";
      notice.value = "";
    }
    void load();
  },
  { immediate: true },
);

watch(
  () => props.active,
  (active) => {
    if (active && !document.hidden) void load();
  },
);
</script>

<template>
  <section class="schedule-panel" aria-label="日程与提醒设置">
    <header class="schedule-panel__heading">
      <div>
        <h4>日程</h4>
        <p>按 Adapter 所在设备的本地时间触发。</p>
      </div>
      <button type="button" :disabled="loading" @click="schedules.push(createSchedule())">
        添加日程
      </button>
    </header>

    <p v-if="loading" class="schedule-panel__message">正在读取日程…</p>
    <p v-if="error" class="schedule-panel__message schedule-panel__message--error" role="alert">
      {{ error }}
    </p>
    <p v-else-if="notice" class="schedule-panel__message" role="status">{{ notice }}</p>

    <div v-if="schedules.length" class="schedule-panel__list">
      <article
        v-for="item in schedules"
        :key="item.id"
        class="schedule-panel__item"
      >
        <div class="schedule-panel__item-heading">
          <label class="schedule-panel__enabled">
            <input v-model="item.enabled" type="checkbox">
            启用
          </label>
          <div class="schedule-panel__item-actions">
            <button
              type="button"
              :disabled="!item.enabled || dirty || !item.title || (item.action !== 'remind' && !item.text) || Boolean(pendingTest)"
              :title="dirty ? '请先保存日程再测试' : undefined"
              @click="void test(item)"
            >
              {{ pendingTest === item.id ? "提交中…" : "测试" }}
            </button>
            <button
              type="button"
              class="schedule-panel__delete"
              @click="schedules = schedules.filter((schedule) => schedule.id !== item.id)"
            >
              删除
            </button>
          </div>
        </div>

        <div class="schedule-panel__fields">
          <label>
            <span>事项名称</span>
            <input v-model="item.title" type="text" maxlength="100" placeholder="例如：下班回家">
          </label>
          <label>
            <span>触发方式</span>
            <select v-model="item.action">
              <option value="remind">到点主动提醒</option>
              <option value="context">附加到下一次对话</option>
              <option value="both">提醒并附加情境</option>
            </select>
          </label>
          <label class="schedule-panel__wide">
            <span>{{ item.action === "remind" ? "提醒内容" : "情境内容" }}</span>
            <textarea
              v-model="item.text"
              maxlength="2000"
              rows="3"
              :placeholder="item.action === 'remind' ? '留空时使用事项名称' : '写下触发时要带入本轮对话的情境'"
            />
          </label>
          <label>
            <span>重复</span>
            <select v-model="item.repeat">
              <option value="once">单次</option>
              <option value="interval">按间隔重复</option>
            </select>
          </label>
          <label v-if="item.repeat === 'once'">
            <span>触发时间</span>
            <input v-model="item.at" type="datetime-local">
          </label>
          <template v-else>
            <label>
              <span>开始时间</span>
              <input v-model="item.start_at" type="datetime-local">
            </label>
            <label>
              <span>重复间隔</span>
              <div class="schedule-panel__interval">
                <input v-model.number="item.every" type="number" min="1" max="999">
                <select v-model="item.unit">
                  <option v-for="unit in units" :key="unit.value" :value="unit.value">
                    {{ unit.label }}
                  </option>
                </select>
              </div>
            </label>
            <fieldset v-if="item.unit === 'week'" class="schedule-panel__wide">
              <legend>重复星期</legend>
              <label
                v-for="(label, index) in weekdays"
                :key="label"
                class="schedule-panel__weekday"
              >
                <input
                  type="checkbox"
                  :checked="item.weekdays?.includes(index)"
                  @change="toggleWeekday(item, index)"
                >
                {{ label }}
              </label>
            </fieldset>
          </template>
        </div>
      </article>
    </div>
    <p v-else-if="!loading" class="schedule-panel__empty">还没有日程。</p>

    <footer class="schedule-panel__footer">
      <span>错过提醒只补发最近 15 分钟内的事项；情境在 24 小时内有效。</span>
      <button type="button" :disabled="saving || !dirty" @click="void save()">
        {{ saving ? "保存中…" : "保存日程" }}
      </button>
    </footer>
  </section>
</template>

<style scoped>
.schedule-panel {
  margin-top: 14px;
  border-top: 1px solid #394144;
}

.schedule-panel__heading,
.schedule-panel__item-heading,
.schedule-panel__item-actions,
.schedule-panel__footer,
.schedule-panel__interval {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.schedule-panel__heading {
  padding: 13px 0 6px;
}

.schedule-panel__heading h4 {
  margin: 0;
  font-size: 13px;
}

.schedule-panel__heading p,
.schedule-panel__message,
.schedule-panel__empty,
.schedule-panel__footer span {
  margin: 4px 0 0;
  color: #a7b2af;
  font-size: 11px;
  line-height: 1.5;
}

.schedule-panel__message--error {
  color: #e7bcb3;
}

.schedule-panel__item {
  padding: 14px 0;
  border-top: 1px solid #333a3d;
}

.schedule-panel__item-heading {
  margin-bottom: 12px;
}

.schedule-panel__enabled,
.schedule-panel__weekday {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: #d2dcda;
  font-size: 12px;
}

.schedule-panel__fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.schedule-panel__fields > label {
  display: grid;
  min-width: 0;
  gap: 5px;
  color: #c2cbc9;
  font-size: 11px;
}

.schedule-panel__wide {
  grid-column: 1 / -1;
}

.schedule-panel input[type="text"],
.schedule-panel input[type="number"],
.schedule-panel input[type="datetime-local"],
.schedule-panel select,
.schedule-panel textarea {
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
  min-height: 36px;
  padding: 7px 9px;
  border: 1px solid #454e51;
  border-radius: 4px;
  background: #171b1d;
  color: #e0e7e5;
  font: inherit;
}

.schedule-panel textarea {
  resize: vertical;
  line-height: 1.5;
}

.schedule-panel__interval {
  justify-content: flex-start;
}

.schedule-panel__interval input {
  flex: 0 1 100px;
}

.schedule-panel__interval select {
  flex: 1 1 120px;
}

.schedule-panel fieldset {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 16px;
  min-width: 0;
  margin: 0;
  padding: 9px 0 0;
  border: 0;
}

.schedule-panel legend {
  margin-bottom: 7px;
  color: #c2cbc9;
  font-size: 11px;
}

.schedule-panel__footer {
  align-items: flex-end;
  padding: 12px 0;
  border-top: 1px solid #333a3d;
}

.schedule-panel__footer span {
  max-width: 560px;
}

.schedule-panel button {
  min-height: 32px;
  padding: 0 10px;
  border: 1px solid #637e72;
  border-radius: 4px;
  background: #b9d7c9;
  color: #152c23;
  cursor: pointer;
  font: inherit;
  font-size: 11px;
  font-weight: 600;
}

.schedule-panel button:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.schedule-panel .schedule-panel__delete {
  border-color: #744c47;
  background: #493330;
  color: #f0cbc3;
}

@media (max-width: 640px) {
  .schedule-panel__fields {
    grid-template-columns: minmax(0, 1fr);
  }

  .schedule-panel__wide {
    grid-column: auto;
  }

  .schedule-panel__footer {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
