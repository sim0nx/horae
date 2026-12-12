<script setup lang="ts">
import { mdiCheck, mdiContentCopy } from '@mdi/js'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

/** A shell snippet in a terminal-style frame with a copy button. Lines starting with "#" are shown as comments. */
const props = defineProps<{ title?: string; code: string }>()

const { t } = useI18n()
const copied = ref(false)
const lines = computed(() => props.code.replace(/\n+$/, '').split('\n'))

async function copy(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.code)
    copied.value = true
    setTimeout(() => (copied.value = false), 1500)
  } catch {
    copied.value = false // clipboard blocked (e.g. plain HTTP): the text can still be selected by hand
  }
}
</script>

<template>
  <div class="terminal">
    <div class="terminal__bar">
      <span class="terminal__dot" /><span class="terminal__dot" /><span class="terminal__dot" />
      <span class="terminal__title mono">{{ title ?? 'shell' }}</span>
      <v-btn
        :icon="copied ? mdiCheck : mdiContentCopy"
        size="x-small"
        variant="text"
        class="terminal__copy"
        :aria-label="t('common.copy')"
        :title="copied ? t('common.copied') : t('common.copy')"
        @click="copy"
      />
    </div>
    <pre
      class="terminal__body"
    ><code><template v-for="(line, index) in lines" :key="index"><span :class="{ 'terminal__comment': line.startsWith('#') }">{{ line }}</span>{{ index < lines.length - 1 ? '\n' : '' }}</template></code></pre>
  </div>
</template>

<style scoped>
.terminal {
  border-radius: 10px;
  overflow: hidden;
  background: #0a0f1c;
  border: 1px solid rgba(148, 163, 184, 0.18);
}
.terminal__bar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px 6px 12px;
  background: #111827;
  border-bottom: 1px solid rgba(148, 163, 184, 0.14);
}
.terminal__dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: #334155;
}
.terminal__title {
  margin-left: 8px;
  font-size: 0.72rem;
  color: #94a3b8;
  flex: 1;
}
.terminal__copy {
  color: #94a3b8;
}
.terminal__body {
  margin: 0;
  padding: 12px 14px;
  overflow-x: auto;
  font-size: 0.8rem;
  line-height: 1.6;
  color: #e2e8f0;
}
.terminal__body code {
  background: none;
  padding: 0;
  font-size: inherit;
}
.terminal__comment {
  color: #64748b;
}
</style>
