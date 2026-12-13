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
import DayDial from '@/components/DayDial.vue'
import AgendaList from '@/views/calendar/AgendaList.vue'
import DayPanel from '@/views/calendar/DayPanel.vue'
import EventDialog from '@/views/calendar/EventDialog.vue'
import MonthGrid from '@/views/calendar/MonthGrid.vue'
import TimeGrid from '@/views/calendar/TimeGrid.vue'

/** The own and shared calendars; mode and date are in the URL, so that "back" and bookmarks work. */
const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const store = useCollectionsStore()
// with enough room, a panel beside the calendar shows the chosen day and event
const { smAndDown: mobile, lgAndUp: wide } = useDisplay()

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
// not on `days` itself: choosing another day of the same week needs nothing new
watch(() => days.value.map(isoDate).join(), load, { immediate: true })
onMounted(async () => {
  try {
    await store.load()
  } catch (err) {
    error.value = errorMessage(err)
  }
  // from a contact: "invite to a meeting"
  const { inviteEmail, inviteName, ...rest } = window.history.state as Record<string, unknown>
  if (typeof inviteEmail === 'string') {
    window.history.replaceState(rest, '') // only once, not again after a reload
    invite.value = { email: inviteEmail, name: typeof inviteName === 'string' ? inviteName : '' }
    createNow()
  }
})

const entries = computed(() => occurrences.value.filter((item) => !store.hidden.includes(item.collection_id)).map(toEntry))
const own = computed(() => {
  const ids = new Set(store.calendars.filter((item) => item.is_owner && !item.transparent).map((item) => item.id))
  return occurrences.value.filter((item) => ids.has(item.collection_id)).map(toEntry)
})
const colors = computed(() => Object.fromEntries(store.calendars.map((item) => [item.id, colorOf(item)])))
const writable = computed(() => store.calendars.filter((item) => item.can_write && item.components.includes('VEVENT')))

// --- choosing --------------------------------------------------------------------------------------------------------
const keyOf = (entry: Entry): string => entry.occurrence.item_id + entry.occurrence.key
const selectedKey = ref('')
const selected = computed(() => entries.value.find((entry) => keyOf(entry) === selectedKey.value) ?? null)

// what the panel describes is marked in the calendar
const marked = computed(() => (wide.value ? selectedKey.value : ''))
const chosen = computed(() => (wide.value && mode.value !== 'day' ? isoDate(date.value) : ''))

/** A day: chosen in the panel, or opened where there is none. */
function chooseDay(day: Date): void {
  selectedKey.value = ''
  if (wide.value && mode.value !== 'agenda') void router.replace({ name: 'home', query: { view: mode.value, date: isoDate(day) } })
  else show({ view: 'day', date: day })
}

// --- dialog ----------------------------------------------------------------------------------------------------------
const dialogOpen = ref(false)
const opened = ref<Occurrence | null>(null)
const newStart = ref<Date>(new Date())
const newAllDay = ref(false)
const invite = ref<{ email: string; name: string } | null>(null)
watch(dialogOpen, (isOpen) => {
  if (!isOpen) invite.value = null
})

function open(occurrence: Occurrence): void {
  opened.value = occurrence
  dialogOpen.value = true
}

/** The first click chooses an event for the panel, the second one opens it. */
function openEvent(entry: Entry): void {
  if (!wide.value || selectedKey.value === keyOf(entry)) {
    open(entry.occurrence)
    return
  }
  selectedKey.value = keyOf(entry)
  const day = startOfDay(entry.start)
  // a long event may have begun before the days shown
  if (mode.value !== 'agenda' && days.value.some((item) => item.getTime() === day.getTime()))
    void router.replace({ name: 'home', query: { view: mode.value, date: isoDate(day) } })
}

function create(start: Date, allDay: boolean): void {
  if (!writable.value.length) return
  opened.value = null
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
    <v-btn-toggle
      :class="{ 'calendar__modes--phone': mobile }"
      :model-value="mode"
      mandatory
      density="comfortable"
      variant="outlined"
      divided
      color="primary"
      @update:model-value="(view) => show({ view })"
    >
      <v-btn v-for="value in CALENDAR_MODES" :key="value" :value="value">{{ t(`calendar.modes.${value}`) }}</v-btn>
    </v-btn-toggle>
    <v-btn
      color="primary"
      class="calendar__new"
      :icon="mobile ? mdiPlus : undefined"
      :prepend-icon="mobile ? undefined : mdiPlus"
      :size="mobile ? 'small' : undefined"
      :rounded="mobile ? 'circle' : 'lg'"
      :text="mobile ? undefined : t('calendar.create')"
      :aria-label="t('calendar.create')"
      :disabled="store.loaded && !writable.length"
      @click="createNow"
    />
  </div>

  <!-- where the navigation, which has the same list, is not always visible -->
  <div v-if="mobile" class="d-flex flex-wrap ga-2 mb-4">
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
  <day-dial v-if="mobile && (mode === 'day' || mode === 'agenda')" :day="date" :entries="entries" :colors="colors" class="calendar__dial" @select="openEvent" />
  <div class="calendar__main">
    <v-card class="calendar__card">
      <v-progress-linear :active="loading" indeterminate absolute color="primary" height="2" />
      <month-grid
        v-if="mode === 'month'"
        :days="days"
        :month="date.getMonth()"
        :entries="entries"
        :colors="colors"
        :selected="marked"
        :chosen="chosen"
        @open="openEvent"
        @create="(day) => create(day, true)"
        @day="chooseDay"
      />
      <agenda-list v-else-if="mode === 'agenda'" :days="days" :entries="entries" :colors="colors" :selected="marked" @open="openEvent" @day="chooseDay" />
      <time-grid
        v-else
        :key="mode"
        :days="days"
        :entries="entries"
        :colors="colors"
        :selected="marked"
        :chosen="chosen"
        @open="openEvent"
        @create="(start) => create(start, false)"
        @day="chooseDay"
      />
    </v-card>
    <day-panel v-if="wide" :day="date" :entries="entries" :own="own" :colors="colors" :selected="selected" @select="openEvent" @open="open" @changed="load" />
  </div>

  <event-dialog v-model="dialogOpen" :occurrence="opened" :start="newStart" :all-day="newAllDay" :calendars="writable" :invite="invite" @changed="load" />
</template>

<style scoped>
.calendar__title {
  font-size: 1.5rem;
  font-weight: 600;
  letter-spacing: -0.02em;
}
.calendar__modes--phone {
  order: 1;
  width: 100%;
}
.calendar__modes--phone :deep(.v-btn) {
  flex: 1;
}
.calendar__main {
  display: flex;
  align-items: flex-start;
  gap: 24px;
}
.calendar__card {
  flex: 1;
  min-width: 0;
  overflow-x: auto;
}
.calendar__dial {
  max-width: 210px;
  margin: 0 auto 16px;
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
