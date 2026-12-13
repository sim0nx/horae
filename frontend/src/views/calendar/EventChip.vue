<script setup lang="ts">
import { mdiHelpCircleOutline, mdiLock, mdiSync } from '@mdi/js'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { Entry } from '@/composables/calendar'

/** One event in any of the calendar views; the colour is the one of its calendar. */
const props = defineProps<{ entry: Entry; color: string; time?: string; block?: boolean; short?: boolean; selected?: boolean }>()

const { t } = useI18n()
const occurrence = computed(() => props.entry.occurrence)
const title = computed(() => occurrence.value.summary || t('calendar.untitled'))
const muted = computed(() => occurrence.value.status === 'cancelled' || occurrence.value.answer === 'declined')
const open = computed(() => occurrence.value.status === 'tentative' || occurrence.value.answer === 'needs-action' || occurrence.value.answer === 'tentative')
</script>

<template>
  <button
    type="button"
    class="event-chip"
    :class="{ 'event-chip--block': block, 'event-chip--short': short, 'event-chip--muted': muted, 'event-chip--open': open, 'event-chip--selected': selected }"
    :style="{ '--event-color': color }"
    :aria-current="selected || undefined"
    :title="[time, title, occurrence.location].filter(Boolean).join(' · ')"
  >
    <span v-if="time" class="event-chip__time mono">{{ time }}</span>
    <span class="event-chip__title">{{ title }}</span>
    <v-icon v-if="occurrence.answer === 'needs-action'" :icon="mdiHelpCircleOutline" size="12" :aria-label="t('calendar.answers.needs-action')" />
    <v-icon v-if="occurrence.recurring" :icon="mdiSync" size="12" :aria-label="t('calendar.recurring')" />
    <v-icon v-if="occurrence.visibility !== 'public' || occurrence.reduced" :icon="mdiLock" size="12" :aria-label="t('calendar.private')" />
  </button>
</template>

<style scoped>
.event-chip {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
  margin-bottom: 2px;
  padding: 1px 5px;
  border-left: 3px solid var(--event-color);
  border-radius: 4px 7px 7px 4px;
  background: color-mix(in srgb, var(--event-color) 32%, rgb(var(--v-theme-surface)));
  font-size: 0.75rem;
  line-height: 1.45;
  text-align: left;
  overflow: hidden;
}
.event-chip:hover,
.event-chip:focus-visible {
  background: color-mix(in srgb, var(--event-color) 46%, rgb(var(--v-theme-surface)));
  outline: none;
}
.event-chip:focus-visible,
.event-chip--selected {
  outline: 2px solid rgb(var(--v-theme-on-surface));
  outline-offset: -1px;
}
.event-chip--selected {
  position: relative;
  z-index: 2;
  box-shadow: 0 5px 22px color-mix(in srgb, var(--event-color) 50%, transparent);
}
.event-chip__time {
  flex: none;
  font-size: 0.7rem;
  opacity: 0.85;
}
.event-chip__title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.event-chip--open {
  border-left-style: dashed;
  background: color-mix(in srgb, var(--event-color) 13%, rgb(var(--v-theme-surface)));
}
.event-chip--muted {
  opacity: 0.55;
}
.event-chip--muted .event-chip__title {
  text-decoration: line-through;
}
.event-chip--block {
  flex-wrap: wrap;
  align-content: flex-start;
  align-items: flex-start;
  height: 100%;
  margin: 0;
  padding-top: 2px;
}
.event-chip--short {
  flex-wrap: nowrap;
  align-items: center;
  padding-top: 1px;
}
.event-chip--block:not(.event-chip--short) .event-chip__title {
  flex-basis: 100%;
  order: 3;
  white-space: normal;
  font-weight: 500;
}
</style>
