<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import { entriesOn, type Entry, isLong } from '@/composables/calendar'
import { arc, CENTER, hourOf, point, RADIUS, spanOn, WORK_END, WORK_START } from '@/composables/dial'
import { isoDate, isoDateTime } from '@/composables/format'
import { useNow } from '@/composables/now'

/** A day as a 24-hour dial: the events as arcs, the working day as a lighter band, now as a point. */
const props = withDefaults(defineProps<{ day?: Date | null; entries?: Entry[]; colors?: Record<string, string>; selected?: string }>(), {
  day: null,
  entries: () => [],
  colors: () => ({}),
  selected: '',
})
const emit = defineEmits<{ select: [entry: Entry] }>()

const { t } = useI18n()
const now = useNow()
const shown = computed(() => props.day ?? new Date(now.value.getFullYear(), now.value.getMonth(), now.value.getDate()))
const today = computed(() => isoDate(shown.value) === isoDate(now.value))
const arcs = computed(() =>
  entriesOn(props.entries, shown.value)
    .filter((entry) => !isLong(entry))
    .map((entry) => {
      const key = entry.occurrence.item_id + entry.occurrence.key
      return {
        key,
        entry,
        path: arc(spanOn(entry, shown.value)),
        color: props.colors[entry.occurrence.collection_id] ?? 'currentColor',
        selected: key === props.selected,
      }
    }),
)
const hand = computed(() => point(hourOf(now.value)))
const labels = [0, 6, 12, 18].map((hour) => ({ hour, ...point(hour, 41) }))
const band = arc({ from: WORK_START, to: WORK_END })
const time = computed(() => isoDateTime(now.value).slice(11))
const weekday = computed(() => t(`calendar.weekdays.${String(shown.value.getDay())}`))
</script>

<template>
  <svg viewBox="0 0 150 150" class="dial" role="img" :aria-label="t('calendar.dial', { day: isoDate(shown), n: arcs.length })">
    <circle :cx="CENTER" :cy="CENTER" :r="RADIUS" class="dial__track" />
    <path :d="band" class="dial__band" />
    <g v-for="item in arcs" :key="item.key" class="dial__event" @click="emit('select', item.entry)">
      <path v-if="item.selected" :d="item.path" class="dial__halo" :style="{ stroke: item.color }" />
      <path :d="item.path" class="dial__arc" :style="{ stroke: item.color }" />
    </g>
    <text v-for="label in labels" :key="label.hour" :x="label.x" :y="label.y + 3" class="dial__hour">{{ label.hour }}</text>
    <circle v-if="today" :cx="hand.x" :cy="hand.y" r="6" class="dial__now" />
    <text :x="CENTER" :y="CENTER + 4" class="dial__time mono">{{ today ? time : isoDate(shown).slice(5) }}</text>
    <text :x="CENTER" :y="CENTER + 17" class="dial__hour">{{ weekday }}</text>
  </svg>
</template>

<style scoped>
.dial {
  display: block;
  width: 100%;
}
.dial__track,
.dial__band,
.dial__arc,
.dial__halo {
  fill: none;
  stroke-width: 10;
  stroke-linecap: round;
}
.dial__track {
  stroke: rgb(var(--v-theme-dial));
}
.dial__band {
  stroke: rgb(var(--v-theme-dial-band));
}
.dial__halo {
  stroke-width: 18;
  opacity: 0.35;
}
.dial__event {
  cursor: pointer;
}
.dial__now {
  fill: rgb(var(--v-theme-background));
  stroke: rgb(var(--v-theme-now));
  stroke-width: 3;
  pointer-events: none;
}
.dial__hour,
.dial__time {
  text-anchor: middle;
  fill: rgb(var(--v-theme-on-background));
}
.dial__hour {
  font-size: 8.5px;
  opacity: var(--v-medium-emphasis-opacity);
}
.dial__time {
  font-size: 18px;
  font-weight: 500;
}
</style>
