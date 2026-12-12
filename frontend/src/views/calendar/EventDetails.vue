<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { CalendarEvent } from '@/api/types'
import { addDays, parseIsoDate } from '@/composables/calendar'
import { isoDate } from '@/composables/format'
import { safeLink } from '@/composables/links'

/** An event the user may not change. */
const props = defineProps<{ event: CalendarEvent }>()

const { t } = useI18n()
const when = computed(() => {
  const { start, end, all_day: allDay, timezone } = props.event
  if (allDay) {
    const next = parseIsoDate(end)
    const last = next ? isoDate(addDays(next, -1)) : end
    return last > start ? `${start} – ${last}` : start
  }
  const until = end.slice(0, 10) === start.slice(0, 10) ? end.slice(11, 16) : end.slice(0, 16).replace('T', ' ')
  return `${start.slice(0, 16).replace('T', ' ')} – ${until}${timezone ? ` (${timezone})` : ''}`
})
const link = computed(() => safeLink(props.event.url))
</script>

<template>
  <v-alert v-if="event.reduced" type="info" variant="tonal" class="mb-4" :text="t('calendar.reduced')" />
  <dl class="event-details">
    <dt>{{ t('calendar.form.start') }}</dt>
    <dd class="mono">{{ when }}</dd>
    <template v-if="event.rrule">
      <dt>{{ t('calendar.repeat.label') }}</dt>
      <dd class="mono">{{ event.rrule }}</dd>
    </template>
    <template v-if="event.location">
      <dt>{{ t('calendar.form.location') }}</dt>
      <dd>{{ event.location }}</dd>
    </template>
    <template v-if="event.url">
      <dt>{{ t('calendar.form.url') }}</dt>
      <dd>
        <a v-if="link" :href="link" target="_blank" rel="noopener noreferrer">{{ event.url }}</a>
        <template v-else>{{ event.url }}</template>
      </dd>
    </template>
    <template v-if="event.organizer">
      <dt>{{ t('calendar.form.organizer') }}</dt>
      <dd>{{ event.organizer.name || event.organizer.email }}</dd>
    </template>
    <template v-if="event.attendees.length">
      <dt>{{ t('calendar.form.attendees') }}</dt>
      <dd>
        <div v-for="attendee in event.attendees" :key="attendee.email">
          {{ attendee.name || attendee.email }} <span class="text-medium-emphasis">· {{ t(`calendar.answers.${attendee.status}`) }}</span>
        </div>
      </dd>
    </template>
    <template v-if="event.description">
      <dt>{{ t('calendar.form.description') }}</dt>
      <dd class="event-details__text">{{ event.description }}</dd>
    </template>
  </dl>
</template>

<style scoped>
.event-details {
  display: grid;
  grid-template-columns: minmax(90px, auto) 1fr;
  gap: 10px 20px;
}
.event-details dt {
  opacity: var(--v-medium-emphasis-opacity);
}
.event-details dd {
  min-width: 0;
  overflow-wrap: anywhere;
}
.event-details__text {
  white-space: pre-line;
}
</style>
