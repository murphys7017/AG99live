<script setup lang="ts">
import { computed, ref } from "vue";

const props = defineProps<{
  canPreview: boolean;
  pending: boolean;
  status: string;
}>();

const emit = defineEmits<{ preview: [prompt: string] }>();
const prompt = ref("A person gently nods and shifts their shoulders.");
const canSubmit = computed(() => props.canPreview && !props.pending && !!prompt.value.trim());

function submit(): void {
  if (canSubmit.value) emit("preview", prompt.value.trim());
}
</script>

<template>
  <section class="web-control-settings-group ardy-motion-preview">
    <header>
      <h2>ARDY 身体动作预览</h2>
      <span>独立验证</span>
    </header>
    <label class="web-control-field">
      <span class="web-control-field__label">动作提示词</span>
      <input
        v-model="prompt"
        type="text"
        maxlength="512"
        autocomplete="off"
        placeholder="Describe one short body movement"
        @keydown.enter.prevent="submit"
      />
    </label>
    <div class="web-control-form-actions">
      <button
        type="button"
        class="web-control-refresh"
        :disabled="!canSubmit"
        @click="submit"
      >{{ pending ? "生成中…" : "生成并播放" }}</button>
      <span v-if="status" class="ardy-motion-preview__status" role="status">{{ status }}</span>
    </div>
  </section>
</template>

<style scoped>
.ardy-motion-preview {
  margin-bottom: 16px;
}

.ardy-motion-preview input {
  min-height: 36px;
  padding: 7px 10px;
  border: 1px solid var(--web-control-border, #64748b);
  border-radius: 4px;
  color: inherit;
  background: var(--web-control-input, #202628);
}

.ardy-motion-preview__status {
  color: var(--web-control-muted, #94a3b8);
  font-size: 13px;
}
</style>
