<script setup lang="ts">
import { mdiCalendarBlank } from '@mdi/js'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import EmptyState from '@/components/EmptyState.vue'
import { entriesOn, type Entry, isLong } from '@/composables/calendar'
import { isoDate, isoDateTime } from '@/composables/format'
import EventChip from '@/views/calendar/EventChip.vue'

/** The coming days with their events; days without any are left out. */
const props = defineProps<{ days: Date[]; entries: Entry[]; colors: Record<string, string>; selected?: string }>()
const emit = defineEmits<{ open: [entry: Entry]; day: [day: Date] }>()

const { t } = useI18n()
const rows = computed(() => props.days.map((day) => ({ day, iso: isoDate(day), entries: entriesOn(props.entries, day) })).filter((row) => row.entries.length))

function timeOf(entry: Entry, day: Date): string {
  if (isLong(entry)) return t('calendar.allDay')
  return `${entry.start < day ? '00:00' : isoDateTime(entry.start).slice(11)}–${isoDateTime(entry.end).slice(11)}`
}
</script>

<template>
  <empty-state v-if="!rows.length" :icon="mdiCalendarBlank" :title="t('calendar.nothing')" />
  <div v-for="row in rows" :key="row.iso" class="agenda__day">
    <button type="button" class="agenda__date" @click="emit('day', row.day)">
      <span class="mono">{{ row.iso }}</span>
      <span class="text-medium-emphasis ml-2">{{ t(`calendar.weekdays.${String(row.day.getDay())}`) }}</span>
    </button>
    <div class="flex-grow-1">
      <event-chip
        v-for="entry in row.entries"
        :key="entry.occurrence.item_id + entry.occurrence.key"
        :entry="entry"
        :color="colors[entry.occurrence.collection_id] ?? ''"
        :time="timeOf(entry, row.day)"
        :selected="entry.occurrence.item_id + entry.occurrence.key === selected"
        class="agenda__event"
        @click="emit('open', entry)"
      />
    </div>
  </div>
</template>

<style scoped>
.agenda__day {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding: 10px 16px;
  border-bottom: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
}
.agenda__date {
  width: 150px;
  align-self: flex-start;
  padding-top: 3px;
  text-align: left;
  font-size: 0.82rem;
}
.agenda__event {
  padding-block: 5px;
  font-size: 0.85rem;
}
</style>
