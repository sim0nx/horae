<script setup lang="ts">
import { mdiAccountMultiple, mdiMapMarker, mdiSync } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { Answer, CalendarEvent, Occurrence } from '@/api/types'
import DayDial from '@/components/DayDial.vue'
import { colorOf, entriesOn, type Entry, isLong } from '@/composables/calendar'
import { clock, nextFree } from '@/composables/dial'
import { isoDate, isoDateTime } from '@/composables/format'
import { useNow } from '@/composables/now'
import { useCollectionsStore } from '@/stores/collections'
import { useNotifyStore } from '@/stores/notify'

/** Beside the calendar: the chosen day as a dial, the chosen event, and when there is time. */
const props = defineProps<{
  day: Date
  entries: Entry[]
  /** Entries of the own calendars, which decide about free time. */
  own: Entry[]
  colors: Record<string, string>
  selected: Entry | null
}>()
const emit = defineEmits<{ select: [entry: Entry]; open: [occurrence: Occurrence]; changed: [] }>()

const { t } = useI18n()
const notify = useNotifyStore()
const now = useNow()
const store = useCollectionsStore()

const key = computed(() => (props.selected ? props.selected.occurrence.item_id + props.selected.occurrence.key : ''))
const count = computed(() => entriesOn(props.entries, props.day).length)
const free = computed(() => nextFree(props.own, props.day, now.value))
const when = computed(() => {
  const entry = props.selected
  if (!entry) return ''
  if (isLong(entry)) return t('calendar.allDay')
  return `${isoDateTime(entry.start).slice(11)} – ${isoDateTime(entry.end).slice(11)}`
})

// --- people and the own answer are not in the list of events ----------------------------------------------------------
const details = ref<CalendarEvent | null>(null)
let controller: AbortController | null = null
watch(
  () => props.selected?.occurrence,
  async (occurrence) => {
    controller?.abort()
    details.value = null
    if (!occurrence) return
    const current = new AbortController()
    controller = current
    try {
      details.value = await api.get<CalendarEvent>(`/events/${occurrence.item_id}`, { query: { key: occurrence.key }, signal: current.signal })
    } catch (err) {
      if (!current.signal.aborted) notify.error(errorMessage(err))
    }
  },
  { immediate: true },
)
const home = computed(() => {
  const item = store.calendars.find((row) => row.id === props.selected?.occurrence.collection_id)
  return item ? { color: colorOf(item), text: item.is_owner ? item.display_name : `${item.display_name} · ${item.owner.display_name}` } : null
})
const people = computed(() => {
  const attendees = details.value?.attendees ?? []
  return attendees.length ? t('calendar.people', { n: attendees.length, yes: attendees.filter((item) => item.status === 'accepted').length }) : ''
})

const ANSWERS = ['accepted', 'tentative', 'declined'] as const satisfies Answer[]
const busy = ref(false)
async function answer(status: Answer): Promise<void> {
  const occurrence = props.selected?.occurrence
  if (!occurrence) return
  busy.value = true
  try {
    await api.post(`/events/${occurrence.item_id}/answer`, { status, key: occurrence.key })
    notify.success(t('calendar.answered'))
    emit('changed')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <aside class="day-panel">
    <day-dial :day="day" :entries="entries" :colors="colors" :selected="key" class="day-panel__dial" @select="(entry) => emit('select', entry)" />
    <v-card class="pa-4" aria-live="polite">
      <template v-if="selected">
        <div class="mono text-body-2" :style="{ color: 'rgb(var(--v-theme-primary))' }">{{ when }}</div>
        <div class="day-panel__title">{{ selected.occurrence.summary || t('calendar.untitled') }}</div>
        <div v-if="home" class="day-panel__row"><span class="side-item__color day-panel__color" :style="{ background: home.color }" />{{ home.text }}</div>
        <div v-if="selected.occurrence.location" class="day-panel__row"><v-icon :icon="mdiMapMarker" size="16" />{{ selected.occurrence.location }}</div>
        <div v-if="people" class="day-panel__row"><v-icon :icon="mdiAccountMultiple" size="16" />{{ people }}</div>
        <div v-if="selected.occurrence.recurring" class="day-panel__row"><v-icon :icon="mdiSync" size="16" />{{ t('calendar.recurring') }}</div>
        <div v-if="details?.can_answer && details.answer === 'needs-action'" class="d-flex flex-wrap ga-1 mt-3">
          <v-btn
            v-for="item in ANSWERS"
            :key="item"
            size="small"
            :color="item === 'accepted' ? 'primary' : undefined"
            :variant="item === 'accepted' ? 'flat' : 'tonal'"
            :disabled="busy"
            @click="answer(item)"
            >{{ t(`calendar.answer.${item}`) }}</v-btn
          >
        </div>
        <v-btn variant="outlined" block size="small" class="mt-3" @click="emit('open', selected.occurrence)">{{ t('calendar.open') }}</v-btn>
      </template>
      <template v-else>
        <div class="day-panel__title mt-0">{{ isoDate(day) }}</div>
        <div class="text-medium-emphasis text-body-2">{{ t('calendar.count', { n: count }, count) }}</div>
      </template>
      <v-divider class="my-3" />
      <div class="text-medium-emphasis text-caption">{{ t('calendar.nextFree') }}</div>
      <div class="mono text-body-2">{{ free ? `${clock(free.from)} – ${clock(free.to)}` : t('calendar.noFree') }}</div>
    </v-card>
  </aside>
</template>

<style scoped>
.day-panel {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 16px;
  width: 232px;
}
.day-panel__dial {
  padding: 0 6px;
}
.day-panel__title {
  margin: 2px 0 8px;
  font-size: 1.05rem;
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: -0.01em;
  overflow-wrap: anywhere;
}
.day-panel__color {
  margin: 3px 1px 0;
}
.day-panel__row {
  display: flex;
  gap: 8px;
  margin-top: 6px;
  font-size: 0.84rem;
  overflow-wrap: anywhere;
}
</style>
