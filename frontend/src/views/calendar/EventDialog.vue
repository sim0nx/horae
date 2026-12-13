<script setup lang="ts">
import { mdiClose, mdiDelete } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useDisplay } from 'vuetify'

import { api, errorMessage } from '@/api/client'
import type { Answer, Attendee, CalendarEvent, Collection, DavPrincipal, EventStatus, FreeBusy, Occurrence, Visibility } from '@/api/types'
import CollectionSelect from '@/components/CollectionSelect.vue'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import DateField from '@/components/DateField.vue'
import NameAvatar from '@/components/NameAvatar.vue'
import PrincipalPicker from '@/components/PrincipalPicker.vue'
import { addDays, colorOf, momentIn, parseIsoDate, shiftWallClock } from '@/composables/calendar'
import { isoDate, isoDateTime } from '@/composables/format'
import { requiredLabel } from '@/composables/required'
import { useCollectionsStore } from '@/stores/collections'
import { useInstanceStore } from '@/stores/instance'
import { useNotifyStore } from '@/stores/notify'
import EventDetails from '@/views/calendar/EventDetails.vue'
import RecurrenceField from '@/views/calendar/RecurrenceField.vue'

/** Create or change an event, or answer an invitation. Events the user may not change are only shown. */
const props = defineProps<{
  occurrence: Occurrence | null
  start: Date
  allDay: boolean
  calendars: Collection[]
  invite?: { email: string; name: string } | null
}>()
const open = defineModel<boolean>({ required: true })
const emit = defineEmits<{ changed: [] }>()

const { t } = useI18n()
const notify = useNotifyStore()
const instance = useInstanceStore()
const store = useCollectionsStore()
const { xs } = useDisplay()

const LAST_CALENDAR_KEY = 'horae.last-calendar'
const ALARMS = [0, 5, 10, 15, 30, 60, 120, 1440, 2880, 10080]
const ANSWERS = ['accepted', 'tentative', 'declined'] as const satisfies Answer[]
const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone
const zones = [...new Set([browserZone, 'UTC', ...Intl.supportedValuesOf('timeZone')])]

interface Form {
  collectionId: string
  summary: string
  allDay: boolean
  startDate: string
  startTime: string
  /** The last day of all-day events (the API's end is the day after). */
  endDate: string
  endTime: string
  timezone: string | null
  rrule: string
  location: string
  url: string
  description: string
  transparent: boolean
  visibility: Visibility
  status: EventStatus
  categories: string[]
  alarms: number[]
  attendees: Omit<Attendee, 'status'>[]
}

const form = ref<Form | null>(null)
const event = ref<CalendarEvent | null>(null)
/** Of a series: change this instance, or all of them. */
const scope = ref<'one' | 'all'>('one')
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const key = computed(() => (scope.value === 'one' ? (props.occurrence?.key ?? '') : ''))

function emptyForm(): Form {
  const text = isoDateTime(props.start)
  let preferred = ''
  try {
    preferred = localStorage.getItem(LAST_CALENDAR_KEY) ?? ''
  } catch {
    // ignore
  }
  const calendar =
    props.calendars.find((item) => item.id === preferred) ?? props.calendars.find((item) => item.is_default && item.is_owner) ?? props.calendars[0]
  const end = shiftWallClock(text.replace(' ', 'T'), 60)
  return {
    collectionId: calendar?.id ?? '',
    summary: '',
    allDay: props.allDay,
    startDate: text.slice(0, 10),
    startTime: props.allDay ? '09:00' : text.slice(11),
    endDate: props.allDay ? text.slice(0, 10) : end.slice(0, 10),
    endTime: props.allDay ? '10:00' : end.slice(11),
    timezone: browserZone,
    rrule: '',
    location: '',
    url: '',
    description: '',
    transparent: false,
    visibility: 'public',
    status: 'confirmed',
    categories: [],
    alarms: [],
    attendees: props.invite ? [{ ...props.invite, optional: false }] : [],
  }
}

function formOf(shown: CalendarEvent): Form {
  const lastDay = parseIsoDate(shown.end.slice(0, 10))
  return {
    collectionId: shown.collection_id,
    summary: shown.summary,
    allDay: shown.all_day,
    startDate: shown.start.slice(0, 10),
    startTime: shown.all_day ? '09:00' : shown.start.slice(11, 16),
    endDate: shown.all_day && lastDay ? isoDate(addDays(lastDay, -1)) : shown.end.slice(0, 10),
    endTime: shown.all_day ? '10:00' : shown.end.slice(11, 16),
    timezone: shown.all_day ? browserZone : shown.timezone,
    rrule: shown.rrule,
    location: shown.location,
    url: shown.url,
    description: shown.description,
    transparent: shown.transparent,
    visibility: shown.visibility,
    status: shown.status,
    categories: [...shown.categories],
    alarms: [...shown.alarms],
    attendees: shown.attendees.map(({ email, name, optional }) => ({ email, name, optional })),
  }
}

async function load(): Promise<void> {
  error.value = ''
  event.value = null
  form.value = null
  if (!props.occurrence) {
    form.value = emptyForm()
    return
  }
  loading.value = true
  try {
    const shown = await api.get<CalendarEvent>(`/events/${props.occurrence.item_id}`, { query: { key: key.value } })
    event.value = shown
    if (shown.can_edit) form.value = formOf(shown)
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}
watch(open, (isOpen) => {
  if (!isOpen) return
  scope.value = props.occurrence?.recurring ? 'one' : 'all'
  void load()
  void instance.load().catch(() => null)
})
function choose(value: 'one' | 'all'): void {
  scope.value = value
  void load()
}

// --- times -----------------------------------------------------------------------------------------------------------
const TIME = /^([01]\d|2[0-3]):[0-5]\d$/
const timeRule = (text: string): true | string => TIME.test(text) || t('calendar.form.timeFormat')
const startsAt = computed(() => (form.value ? `${form.value.startDate}T${form.value.startTime}` : ''))
const endsAt = computed(() => (form.value ? `${form.value.endDate}T${form.value.endTime}` : ''))
const valid = computed(() => {
  const data = form.value
  if (!data || !data.summary.trim() || !parseIsoDate(data.startDate) || !parseIsoDate(data.endDate)) return false
  if (data.allDay) return data.endDate >= data.startDate
  return TIME.test(data.startTime) && TIME.test(data.endTime) && endsAt.value >= startsAt.value
})
const orderError = computed(() => {
  const data = form.value
  if (!data || !parseIsoDate(data.startDate) || !parseIsoDate(data.endDate)) return ''
  return (data.allDay ? data.endDate < data.startDate : TIME.test(data.startTime) && TIME.test(data.endTime) && endsAt.value < startsAt.value)
    ? t('calendar.form.endBeforeStart')
    : ''
})

/** A new start moves the end along, as long as both are complete. */
function setStart(part: 'startDate' | 'startTime', value: string): void {
  const data = form.value
  if (!data) return
  const before = startsAt.value
  const end = endsAt.value
  const complete = (): boolean => parseIsoDate(data.startDate) !== null && TIME.test(data.startTime)
  const wasComplete = complete() && parseIsoDate(data.endDate) !== null && TIME.test(data.endTime)
  data[part] = value
  if (!wasComplete || !complete()) return
  const minutes = (new Date(`${startsAt.value}Z`).getTime() - new Date(`${before}Z`).getTime()) / 60_000
  const moved = shiftWallClock(end, minutes)
  data.endDate = moved.slice(0, 10)
  data.endTime = moved.slice(11)
}

// --- attendees -------------------------------------------------------------------------------------------------------
const picked = ref<DavPrincipal | null>(null)
watch(picked, (principal) => {
  const data = form.value
  if (!principal?.email || !data) return
  if (!data.attendees.some((item) => item.email === principal.email)) {
    data.attendees.push({ email: principal.email, name: principal.display_name, optional: false })
    if (principal.kind === 'room' && !data.location) data.location = principal.display_name
  }
  picked.value = null
})
function removeAttendee(email: string): void {
  if (form.value) form.value.attendees = form.value.attendees.filter((item) => item.email !== email)
}
const answerOf = (email: string): Answer | null => event.value?.attendees.find((item) => item.email === email)?.status ?? null

const availability = ref<Record<string, 'free' | 'busy' | 'unknown'>>({})
const times = computed(() => {
  const data = form.value
  if (!data || !valid.value || !data.attendees.length) return null
  const unchanged = event.value && event.value.start.slice(0, 16) === startsAt.value && event.value.end.slice(0, 16) === endsAt.value
  if (unchanged) return null // everybody is busy then: with this event
  const day = parseIsoDate(data.endDate)
  const start = data.allDay ? parseIsoDate(data.startDate) : momentIn(startsAt.value, data.timezone)
  const end = data.allDay && day ? addDays(day, 1) : momentIn(endsAt.value, data.timezone)
  if (!start || start >= end) return null
  return JSON.stringify({ start: start.toISOString(), end: end.toISOString(), email: data.attendees.map((item) => item.email) })
})
let timer: ReturnType<typeof setTimeout> | undefined
watch(times, (value) => {
  clearTimeout(timer)
  availability.value = {}
  if (value === null) return
  timer = setTimeout(() => void checkAvailability(value), 300)
})
async function checkAvailability(value: string): Promise<void> {
  try {
    const rows = await api.get<FreeBusy[]>('/events/freebusy', { query: JSON.parse(value) as Record<string, string | string[]> })
    if (times.value === value)
      availability.value = Object.fromEntries(rows.map((row) => [row.email, !row.known ? 'unknown' : row.busy.length ? 'busy' : 'free']))
  } catch {
    // only a hint: saving works without it
  }
}

/** What the answers add up to, once all are known. */
const summary = computed(() => {
  const rows = form.value?.attendees ?? []
  const states = rows.map((item) => availability.value[item.email])
  if (!rows.length || states.some((state) => state === undefined)) return null
  const names = (state: string): string =>
    rows
      .filter((item) => availability.value[item.email] === state)
      .map((item) => item.name || item.email)
      .join(', ')
  if (names('busy')) return { type: 'warning' as const, text: t('calendar.availability.someBusy', { names: names('busy') }) }
  if (names('unknown')) return { type: 'info' as const, text: t('calendar.availability.someUnknown', { names: names('unknown') }) }
  return { type: 'success' as const, text: t('calendar.availability.allFree') }
})

// --- save, delete, answer --------------------------------------------------------------------------------------------
async function run(action: () => Promise<unknown>, message: string): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await action()
    notify.success(message)
    open.value = false
    emit('changed')
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

function save(): Promise<void> {
  const data = form.value
  if (!data || !valid.value) return Promise.resolve()
  const lastDay = parseIsoDate(data.endDate)
  const body = {
    summary: data.summary.trim(),
    all_day: data.allDay,
    start: data.allDay ? data.startDate : startsAt.value,
    end: data.allDay && lastDay ? isoDate(addDays(lastDay, 1)) : endsAt.value,
    timezone: data.allDay ? null : data.timezone,
    rrule: data.rrule,
    location: data.location,
    url: data.url,
    description: data.description,
    transparent: data.transparent,
    visibility: data.visibility,
    status: data.status,
    categories: data.categories,
    alarms: data.alarms,
    attendees: data.attendees,
  }
  const shown = event.value
  if (shown) {
    return run(() => api.put(`/events/${shown.item_id}`, { ...body, etag: shown.etag }, { query: { key: key.value } }), t('calendar.saved'))
  }
  try {
    localStorage.setItem(LAST_CALENDAR_KEY, data.collectionId)
  } catch {
    // ignore
  }
  return run(() => api.post('/events', { ...body, collection_id: data.collectionId }), t('calendar.saved'))
}

const deleteOpen = ref(false)
async function remove(): Promise<void> {
  const shown = event.value
  if (!shown) return
  await api.delete(`/events/${shown.item_id}`, undefined, { query: { key: key.value, etag: shown.etag } })
  notify.success(t('calendar.deleted'))
  open.value = false
  emit('changed')
}
const deleteText = computed(() => {
  const name = event.value?.summary || t('calendar.untitled')
  const text = t(event.value?.recurring && !key.value ? 'calendar.deleteSeries' : 'calendar.deleteOne', { name })
  return event.value?.role === 'organizer' ? `${text} ${t('calendar.deleteMeeting')}` : text
})

function answer(status: Answer): Promise<void> {
  const shown = event.value
  if (!shown) return Promise.resolve()
  return run(() => api.post(`/events/${shown.item_id}/answer`, { status, key: key.value }), t('calendar.answered'))
}
/** In which calendar an existing event is, and whose that is. */
const home = computed(() => {
  const item = store.calendars.find((row) => row.id === event.value?.collection_id)
  return item ? { color: colorOf(item), text: item.is_owner ? item.display_name : `${item.display_name} · ${item.owner.display_name}` } : null
})
const deletable = computed(() => event.value?.can_edit || event.value?.can_answer)
const heading = computed(() =>
  event.value ? event.value.summary || t('calendar.untitled') : props.occurrence ? props.occurrence.summary : t('calendar.create'),
)
const alarmItems = computed(() =>
  [...new Set([...ALARMS, ...(form.value?.alarms ?? [])])].sort((a, b) => a - b).map((value) => ({ value, title: alarmText(value) })),
)
function alarmText(minutes: number): string {
  if (minutes === 0) return t('calendar.form.atStart')
  if (minutes % 1440 === 0) return t('calendar.form.daysBefore', minutes / 1440)
  if (minutes % 60 === 0) return t('calendar.form.hoursBefore', minutes / 60)
  return t('calendar.form.minutesBefore', minutes)
}
</script>

<template>
  <v-dialog v-model="open" max-width="760" :fullscreen="xs">
    <v-card>
      <v-card-title class="d-flex align-center pt-4">
        <span class="flex-grow-1 text-truncate">{{ heading }}</span>
        <span v-if="home" class="event-form__home"><span class="side-item__color" :style="{ background: home.color }" />{{ home.text }}</span>
        <v-btn :icon="mdiClose" variant="text" size="small" :aria-label="t('common.close')" @click="open = false" />
      </v-card-title>
      <v-card-text>
        <v-btn-toggle
          v-if="occurrence?.recurring"
          :model-value="scope"
          mandatory
          density="compact"
          variant="outlined"
          divided
          color="primary"
          class="mb-4"
          @update:model-value="choose"
        >
          <v-btn value="one">{{ t('calendar.scope.one') }}</v-btn>
          <v-btn value="all">{{ t('calendar.scope.all') }}</v-btn>
        </v-btn-toggle>
        <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
        <v-skeleton-loader v-if="loading" type="article" />

        <event-details v-if="event && !form" :event="event" />

        <v-form v-if="form" id="event-form" class="pt-1" @submit.prevent="save">
          <v-text-field v-model="form.summary" :label="requiredLabel(t('calendar.form.summary'))" maxlength="1000" autofocus />
          <collection-select v-if="!event" v-model="form.collectionId" :items="calendars" :label="t('calendar.form.calendar')" />
          <v-checkbox v-model="form.allDay" :label="t('calendar.form.allDay')" density="compact" hide-details class="mb-2" />
          <div class="event-form__times">
            <date-field
              :model-value="form.startDate"
              :label="requiredLabel(t('calendar.form.start'))"
              @update:model-value="(value) => setStart('startDate', value)"
            />
            <v-text-field
              v-if="!form.allDay"
              :model-value="form.startTime"
              :label="t('calendar.form.time')"
              :rules="[timeRule]"
              placeholder="HH:MM"
              maxlength="5"
              class="mono"
              @update:model-value="(value) => setStart('startTime', value)"
            />
            <date-field v-model="form.endDate" :label="requiredLabel(t(form.allDay ? 'calendar.form.lastDay' : 'calendar.form.end'))" />
            <v-text-field
              v-if="!form.allDay"
              v-model="form.endTime"
              :label="t('calendar.form.time')"
              :rules="[timeRule]"
              placeholder="HH:MM"
              maxlength="5"
              class="mono"
            />
          </div>
          <p v-if="orderError" class="text-error text-body-2 mb-3">{{ orderError }}</p>
          <v-autocomplete
            v-if="!form.allDay"
            v-model="form.timezone"
            :items="zones"
            clearable
            :label="t('calendar.form.timezone')"
            :placeholder="t('calendar.form.floating')"
            persistent-placeholder
          />
          <recurrence-field v-if="!key" v-model="form.rrule" :form="form.allDay ? 'date' : form.timezone ? 'zoned' : 'floating'" class="mb-4" />

          <v-text-field v-model="form.location" :label="t('calendar.form.location')" maxlength="1000" class="mt-4" />

          <principal-picker v-model="picked" :kinds="['individual', 'room', 'resource']" :label="t('calendar.form.invite')" />
          <p v-if="form.attendees.length && instance.instance?.auto_schedule === false" class="text-warning text-body-2 mb-2">
            {{ t('calendar.form.noScheduling') }}
          </p>
          <v-table v-if="form.attendees.length" density="compact" class="mb-4">
            <tbody>
              <tr v-for="attendee in form.attendees" :key="attendee.email">
                <td>
                  <name-avatar :name="attendee.name || attendee.email" :size="26" class="mr-2" />{{ attendee.name || attendee.email }}
                  <span v-if="attendee.email === event?.organizer?.email" class="text-medium-emphasis">({{ t('calendar.form.organizer') }})</span>
                </td>
                <td>
                  <v-chip
                    v-if="availability[attendee.email]"
                    size="x-small"
                    :color="{ free: 'success', busy: 'warning', unknown: undefined }[availability[attendee.email] ?? 'unknown']"
                  >
                    {{ t(`calendar.availability.${availability[attendee.email] ?? 'unknown'}`) }}
                  </v-chip>
                  <span v-else-if="answerOf(attendee.email)" class="text-medium-emphasis text-caption">{{
                    t(`calendar.answers.${answerOf(attendee.email) ?? ''}`)
                  }}</span>
                </td>
                <td style="width: 130px"><v-checkbox v-model="attendee.optional" :label="t('calendar.form.optional')" density="compact" hide-details /></td>
                <td class="text-end" style="width: 48px">
                  <v-btn
                    v-if="attendee.email !== event?.organizer?.email"
                    :icon="mdiClose"
                    variant="text"
                    size="x-small"
                    :aria-label="t('common.remove')"
                    @click="removeAttendee(attendee.email)"
                  />
                </td>
              </tr>
            </tbody>
          </v-table>
          <v-alert v-if="summary" :type="summary.type" variant="tonal" density="compact" class="mb-4" :text="summary.text" />

          <v-textarea v-model="form.description" :label="t('calendar.form.description')" rows="3" auto-grow maxlength="20000" />
          <v-expansion-panels variant="accordion" flat>
            <v-expansion-panel :title="t('calendar.form.more')" class="event-form__more">
              <template #text>
                <v-select v-model="form.alarms" :items="alarmItems" multiple chips closable-chips :label="t('calendar.form.alarms')" />
                <v-select
                  v-model="form.visibility"
                  :items="(['public', 'private', 'confidential'] as const).map((value) => ({ value, title: t(`calendar.visibility.${value}`) }))"
                  :label="t('calendar.form.visibility')"
                />
                <v-select
                  v-model="form.transparent"
                  :items="[false, true].map((value) => ({ value, title: t(value ? 'calendar.form.free' : 'calendar.form.busy') }))"
                  :label="t('calendar.form.showAs')"
                />
                <v-select
                  v-model="form.status"
                  :items="(['confirmed', 'tentative', 'cancelled'] as const).map((value) => ({ value, title: t(`calendar.status.${value}`) }))"
                  :label="t('calendar.form.status')"
                />
                <v-combobox
                  v-model="form.categories"
                  multiple
                  chips
                  closable-chips
                  :label="t('calendar.form.categories')"
                  :hint="t('common.enterEach')"
                  persistent-hint
                  class="mb-4"
                />
                <v-text-field v-model.trim="form.url" :label="t('calendar.form.url')" maxlength="2000" type="url" />
              </template>
            </v-expansion-panel>
          </v-expansion-panels>
        </v-form>
      </v-card-text>
      <v-card-actions>
        <v-btn v-if="deletable" :prepend-icon="mdiDelete" variant="text" color="error" :disabled="busy" @click="deleteOpen = true">{{
          t('common.delete')
        }}</v-btn>
        <v-spacer />
        <template v-if="event?.can_answer">
          <v-btn
            v-for="value in ANSWERS"
            :key="value"
            :variant="event.answer === value ? 'flat' : 'tonal'"
            :color="{ accepted: 'success', tentative: 'warning', declined: 'error' }[value]"
            :disabled="busy"
            @click="answer(value)"
            >{{ t(`calendar.answer.${value}`) }}</v-btn
          >
        </template>
        <v-btn v-else variant="text" @click="open = false">{{ t(form ? 'common.cancel' : 'common.close') }}</v-btn>
        <v-btn v-if="form" type="submit" form="event-form" color="primary" :loading="busy" :disabled="!valid">{{ t('common.save') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <confirm-dialog v-model="deleteOpen" :title="t('calendar.delete')" :text="deleteText" :confirm-label="t('common.delete')" :action="remove" />
</template>

<style scoped>
.event-form__home {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin: 0 12px;
  font-size: 0.85rem;
  font-weight: 400;
  opacity: 0.85;
}
.event-form__times {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 0 8px;
}
.event-form__more :deep(.v-expansion-panel-title),
.event-form__more :deep(.v-expansion-panel-text__wrapper) {
  padding-inline: 0;
}
</style>
