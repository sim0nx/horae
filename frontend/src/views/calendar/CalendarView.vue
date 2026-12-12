<script setup lang="ts">
import { mdiChevronLeft, mdiChevronRight, mdiPlus } from '@mdi/js'
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useDisplay } from 'vuetify'

import { api, errorMessage } from '@/api/client'
import type { Occurrence } from '@/api/types'
import {
  addDays,
  CALENDAR_MODES,
  type CalendarMode,
  colorOf,
  type Entry,
  parseIsoDate,
  startOfDay,
  step,
  toEntry,
  visibleDays,
  weekNumber,
} from '@/composables/calendar'
import { isoDate } from '@/composables/format'
import { useCollectionsStore } from '@/stores/collections'
import AgendaList from '@/views/calendar/AgendaList.vue'
import EventDialog from '@/views/calendar/EventDialog.vue'
import MonthGrid from '@/views/calendar/MonthGrid.vue'
import TimeGrid from '@/views/calendar/TimeGrid.vue'

/** The own and shared calendars; mode and date are in the URL, so that "back" and bookmarks work. */
const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const store = useCollectionsStore()
const { smAndDown: mobile } = useDisplay()

const mode = computed<CalendarMode>(() => CALENDAR_MODES.find((value) => value === route.query.view) ?? (mobile.value ? 'agenda' : 'month'))
const date = computed(() => parseIsoDate(String(route.query.date)) ?? startOfDay(new Date()))
const days = computed(() => visibleDays(mode.value, date.value))

function show(next: { view?: CalendarMode; date?: Date }): void {
  void router.push({ name: 'home', query: { view: next.view ?? mode.value, date: isoDate(next.date ?? date.value) } })
}

const title = computed(() => {
  const iso = isoDate(date.value)
  if (mode.value === 'month') return `${t(`calendar.months.${String(date.value.getMonth())}`)} ${iso.slice(0, 4)}`
  if (mode.value === 'day') return iso
  const last = days.value[days.value.length - 1] ?? date.value
  const span = `${isoDate(days.value[0] ?? date.value)} – ${isoDate(last)}`
  return mode.value === 'week' ? `${t('calendar.week')} ${String(weekNumber(date.value))} · ${span}` : span
})

// --- events ----------------------------------------------------------------------------------------------------------
const occurrences = ref<Occurrence[]>([])
const loading = ref(false)
const error = ref('')
let controller: AbortController | null = null

async function load(): Promise<void> {
  controller?.abort()
  const current = new AbortController()
  controller = current
  loading.value = true
  error.value = ''
  const first = days.value[0] ?? date.value
  const end = addDays(days.value[days.value.length - 1] ?? date.value, 1)
  try {
    // a day more on both sides: all-day events are dates, which the server compares in UTC
    const query = { start: addDays(first, -1).toISOString(), end: addDays(end, 1).toISOString() }
    occurrences.value = await api.get<Occurrence[]>('/events', { query, signal: current.signal })
  } catch (err) {
    if (!current.signal.aborted) error.value = errorMessage(err)
  } finally {
    if (controller === current) loading.value = false
  }
}
watch(days, load, { immediate: true })
onMounted(async () => {
  try {
    await store.load()
  } catch (err) {
    error.value = errorMessage(err)
  }
})

const entries = computed(() => occurrences.value.filter((item) => !store.hidden.includes(item.collection_id)).map(toEntry))
const colors = computed(() => Object.fromEntries(store.calendars.map((item) => [item.id, colorOf(item)])))
const writable = computed(() => store.calendars.filter((item) => item.can_write && item.components.includes('VEVENT')))

// --- dialog ----------------------------------------------------------------------------------------------------------
const dialogOpen = ref(false)
const selected = ref<Occurrence | null>(null)
const newStart = ref<Date>(new Date())
const newAllDay = ref(false)

function openEvent(entry: Entry): void {
  selected.value = entry.occurrence
  dialogOpen.value = true
}

function create(start: Date, allDay: boolean): void {
  if (!writable.value.length) return
  selected.value = null
  newStart.value = start
  newAllDay.value = allDay
  dialogOpen.value = true
}

/** "New event": the next full hour of today, or nine o'clock of the day shown. */
function createNow(): void {
  const now = new Date()
  const start = isoDate(now) === isoDate(date.value) ? new Date(now.setHours(now.getHours() + 1, 0, 0, 0)) : new Date(new Date(date.value).setHours(9))
  create(start, false)
}
</script>

<template>
  <div class="d-flex flex-wrap align-center ga-2 mb-4">
    <h1 class="calendar__title flex-grow-1">{{ title }}</h1>
    <v-btn variant="tonal" @click="show({ date: new Date() })">{{ t('calendar.today') }}</v-btn>
    <div class="text-no-wrap">
      <v-btn :icon="mdiChevronLeft" variant="text" size="small" :aria-label="t('calendar.previous')" @click="show({ date: step(mode, date, -1) })" />
      <v-btn :icon="mdiChevronRight" variant="text" size="small" :aria-label="t('calendar.next')" @click="show({ date: step(mode, date, 1) })" />
    </div>
    <v-btn-toggle :model-value="mode" mandatory density="comfortable" variant="outlined" divided color="primary" @update:model-value="(view) => show({ view })">
      <v-btn v-for="value in CALENDAR_MODES" :key="value" :value="value">{{ t(`calendar.modes.${value}`) }}</v-btn>
    </v-btn-toggle>
    <v-btn color="primary" :prepend-icon="mdiPlus" :disabled="!writable.length" @click="createNow">{{ t('calendar.create') }}</v-btn>
  </div>

  <div class="d-flex flex-wrap ga-2 mb-4">
    <v-chip
      v-for="item in store.calendars"
      :key="item.id"
      size="small"
      :variant="store.hidden.includes(item.id) ? 'outlined' : 'tonal'"
      role="checkbox"
      :aria-checked="!store.hidden.includes(item.id)"
      :class="{ 'calendar__chip--off': store.hidden.includes(item.id) }"
      @click="store.toggle(item.id)"
    >
      <span class="calendar__dot" :style="{ background: colorOf(item) }" />
      {{ item.display_name }}
      <span v-if="!item.is_owner" class="text-medium-emphasis ml-1">({{ item.owner.display_name }})</span>
    </v-chip>
  </div>

  <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
  <v-card class="calendar__card">
    <v-progress-linear :active="loading" indeterminate absolute color="primary" height="2" />
    <month-grid
      v-if="mode === 'month'"
      :days="days"
      :month="date.getMonth()"
      :entries="entries"
      :colors="colors"
      @open="openEvent"
      @create="(day) => create(day, true)"
      @day="(day) => show({ view: 'day', date: day })"
    />
    <agenda-list
      v-else-if="mode === 'agenda'"
      :days="days"
      :entries="entries"
      :colors="colors"
      @open="openEvent"
      @day="(day) => show({ view: 'day', date: day })"
    />
    <time-grid
      v-else
      :key="mode"
      :days="days"
      :entries="entries"
      :colors="colors"
      @open="openEvent"
      @create="(start) => create(start, false)"
      @day="(day) => show({ view: 'day', date: day })"
    />
  </v-card>

  <event-dialog v-model="dialogOpen" :occurrence="selected" :start="newStart" :all-day="newAllDay" :calendars="writable" @changed="load" />
</template>

<style scoped>
.calendar__title {
  font-size: 1.35rem;
  font-weight: 600;
  letter-spacing: -0.02em;
}
.calendar__card {
  overflow-x: auto;
}
.calendar__dot {
  width: 10px;
  height: 10px;
  margin-right: 6px;
  border-radius: 50%;
}
.calendar__chip--off {
  opacity: 0.6;
}
</style>
