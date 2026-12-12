<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { entriesOn, type Entry, isLong, layoutDay } from '@/composables/calendar'
import { isoDate, isoDateTime } from '@/composables/format'
import EventChip from '@/views/calendar/EventChip.vue'

/** A day or a week with hours; long events are shown above. */
const props = defineProps<{ days: Date[]; entries: Entry[]; colors: Record<string, string> }>()
const emit = defineEmits<{ open: [entry: Entry]; create: [start: Date]; day: [day: Date] }>()

const HOUR_HEIGHT = 48
const FIRST_HOUR = 7

const { t } = useI18n()
const now = ref(new Date())
const timer = setInterval(() => (now.value = new Date()), 60_000)
onScopeDispose(() => {
  clearInterval(timer)
})

const scroller = ref<HTMLElement | null>(null)
onMounted(() => {
  scroller.value?.scrollTo({ top: FIRST_HOUR * HOUR_HEIGHT })
})

const columns = computed(() =>
  props.days.map((day) => ({
    day,
    iso: isoDate(day),
    today: isoDate(day) === isoDate(now.value),
    long: entriesOn(props.entries, day).filter(isLong),
    placed: layoutDay(props.entries, day),
  })),
)
const nowTop = computed(() => `${String((100 * (now.value.getHours() * 60 + now.value.getMinutes())) / 1440)}%`)
const grid = computed(() => ({ gridTemplateColumns: `52px repeat(${String(props.days.length)}, minmax(0, 1fr))` }))

/** A click on an empty place starts an event at that half hour. */
function create(day: Date, event: MouseEvent): void {
  const half = Math.floor((2 * event.offsetY) / HOUR_HEIGHT)
  emit('create', new Date(day.getFullYear(), day.getMonth(), day.getDate(), Math.floor(half / 2), half % 2 ? 30 : 0))
}

const key = (entry: Entry): string => entry.occurrence.item_id + entry.occurrence.key
const pad = (hour: number): string => `${String(hour).padStart(2, '0')}:00`
</script>

<template>
  <div class="time">
    <div class="time__head" :style="grid">
      <div />
      <div v-for="column in columns" :key="column.iso" class="time__day" :class="{ 'time__day--today': column.today }">
        <button type="button" class="time__date" @click="emit('day', column.day)">
          {{ t(`calendar.weekdays.${String(column.day.getDay())}`) }} <span class="mono">{{ column.iso.slice(5) }}</span>
        </button>
        <event-chip
          v-for="entry in column.long"
          :key="key(entry)"
          :entry="entry"
          :color="colors[entry.occurrence.collection_id] ?? ''"
          @click="emit('open', entry)"
        />
      </div>
    </div>
    <div ref="scroller" class="time__scroll">
      <div class="time__body" :style="{ ...grid, height: `${24 * HOUR_HEIGHT}px` }">
        <div class="time__hours" aria-hidden="true">
          <span v-for="hour in 23" :key="hour" class="mono" :style="{ top: `${hour * HOUR_HEIGHT}px` }">{{ pad(hour) }}</span>
        </div>
        <div v-for="column in columns" :key="column.iso" class="time__column" @click.self="create(column.day, $event)">
          <div v-if="column.today" class="time__now" :style="{ top: nowTop }" />
          <div
            v-for="box in column.placed"
            :key="key(box.entry)"
            class="time__event"
            :style="{ top: `${box.top}%`, height: `${box.height}%`, left: `${box.left}%`, width: `${box.width}%` }"
          >
            <event-chip
              :entry="box.entry"
              :color="colors[box.entry.occurrence.collection_id] ?? ''"
              :time="isoDateTime(box.entry.start).slice(11)"
              block
              @click="emit('open', box.entry)"
            />
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.time {
  --line: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
}
.time__head {
  display: grid;
  padding-right: 10px;
  border-bottom: var(--line);
}
.time__day {
  min-width: 0;
  padding: 6px 4px;
  border-left: var(--line);
}
.time__date {
  width: 100%;
  padding: 2px 0 4px;
  border-radius: 6px;
  font-size: 0.78rem;
}
.time__date:hover,
.time__date:focus-visible {
  background: rgba(var(--v-theme-on-surface), 0.08);
}
.time__day--today .time__date {
  color: rgb(var(--v-theme-primary));
  font-weight: 600;
}
.time__scroll {
  height: calc(100vh - 310px);
  min-height: 420px;
  overflow-y: scroll;
  scrollbar-width: thin;
}
.time__body {
  position: relative;
  display: grid;
}
.time__hours {
  position: relative;
}
.time__hours span {
  position: absolute;
  right: 8px;
  transform: translateY(-50%);
  font-size: 0.68rem;
  opacity: 0.6;
}
.time__column {
  position: relative;
  border-left: var(--line);
  background: repeating-linear-gradient(to bottom, rgba(var(--v-border-color), var(--v-border-opacity)) 0 1px, transparent 1px 48px);
  cursor: pointer;
}
.time__event {
  position: absolute;
  padding: 0 2px 1px 1px;
}
.time__now {
  position: absolute;
  z-index: 1;
  width: 100%;
  border-top: 2px solid rgb(var(--v-theme-error));
  pointer-events: none;
}
</style>
