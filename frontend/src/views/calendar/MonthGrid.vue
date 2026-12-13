<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import { entriesOn, type Entry, isLong, weekNumber } from '@/composables/calendar'
import { isoDate, isoDateTime } from '@/composables/format'
import EventChip from '@/views/calendar/EventChip.vue'

/** A month: one row per week, up to `MAX` entries per day. */
const props = defineProps<{ days: Date[]; month: number; entries: Entry[]; colors: Record<string, string>; selected?: string; chosen?: string }>()
const emit = defineEmits<{ open: [entry: Entry]; create: [day: Date]; day: [day: Date] }>()

const MAX = 4
const { t } = useI18n()
const today = isoDate(new Date())

const weeks = computed(() =>
  Array.from({ length: props.days.length / 7 }, (_, row) =>
    props.days.slice(row * 7, row * 7 + 7).map((day) => {
      const all = entriesOn(props.entries, day)
      const shown = all.length > MAX ? all.slice(0, MAX - 1) : all
      return { day, iso: isoDate(day), shown, more: all.length - shown.length }
    }),
  ),
)
const weekdays = computed(() => weeks.value[0]?.map(({ day }) => t(`calendar.weekdays.${String(day.getDay())}`)) ?? [])
</script>

<template>
  <div class="month" role="grid">
    <div class="month__head" role="row">
      <div class="month__week" />
      <div v-for="name in weekdays" :key="name" class="month__weekday" role="columnheader">{{ name }}</div>
    </div>
    <div v-for="week in weeks" :key="week[0]?.iso" class="month__row" role="row">
      <div class="month__week mono" :title="t('calendar.week')">{{ week[0] ? weekNumber(week[0].day) : '' }}</div>
      <div
        v-for="cell in week"
        :key="cell.iso"
        class="month__cell"
        :class="{ 'month__cell--other': cell.day.getMonth() !== month, 'month__cell--today': cell.iso === today, 'month__cell--chosen': cell.iso === chosen }"
        role="gridcell"
        @click.self="emit('create', cell.day)"
      >
        <button type="button" class="month__date mono" :aria-label="cell.iso" @click="emit('day', cell.day)">{{ cell.day.getDate() }}</button>
        <event-chip
          v-for="entry in cell.shown"
          :key="`${entry.occurrence.item_id}${entry.occurrence.key}`"
          :entry="entry"
          :color="colors[entry.occurrence.collection_id] ?? ''"
          :selected="entry.occurrence.item_id + entry.occurrence.key === selected"
          :time="isLong(entry) || entry.start < cell.day ? '' : isoDateTime(entry.start).slice(11)"
          @click="emit('open', entry)"
        />
        <button v-if="cell.more" type="button" class="month__more" @click="emit('day', cell.day)">{{ t('calendar.more', { n: cell.more }) }}</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.month {
  --line: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  min-width: 640px;
}
.month__head,
.month__row {
  display: grid;
  grid-template-columns: 34px repeat(7, minmax(0, 1fr));
}
.month__weekday {
  padding: 8px;
  font-size: 0.72rem;
  font-weight: 600;
  text-align: center;
  opacity: var(--v-medium-emphasis-opacity);
}
.month__row {
  border-top: var(--line);
}
.month__week {
  padding-top: 9px;
  text-align: center;
  font-size: 0.7rem;
  opacity: 0.6;
}
.month__cell {
  min-height: 116px;
  padding: 4px;
  border-left: var(--line);
  cursor: pointer;
}
.month__cell--other {
  background: rgba(var(--v-theme-on-surface), 0.025);
}
.month__cell--other .month__date {
  opacity: 0.6;
}
.month__date {
  display: block;
  min-width: 24px;
  height: 24px;
  margin-bottom: 2px;
  padding: 0 4px;
  border-radius: 7px;
  font-size: 0.78rem;
}
.month__date:hover,
.month__date:focus-visible {
  background: rgba(var(--v-theme-on-surface), 0.1);
}
.month__cell--today .month__date {
  background: rgb(var(--v-theme-now));
  color: rgb(var(--v-theme-on-now));
  font-weight: 600;
}
.month__cell--chosen {
  box-shadow: inset 0 2px 0 rgb(var(--v-theme-primary));
}
.month__more {
  padding: 0 6px;
  font-size: 0.72rem;
  opacity: var(--v-medium-emphasis-opacity);
}
.month__more:hover {
  text-decoration: underline;
}
</style>
