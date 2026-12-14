<script setup lang="ts">
import { mdiClose, mdiPlus } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { HoursState } from '@/api/types'
import { WEEKDAYS, byDay, defaultHours, rangeProblem, timezones, toSlots, type DaySlots } from '@/composables/hours'
import { useNotifyStore } from '@/stores/notify'

/** Working hours (RFC 7953 availability) of the caller or of a room: weekday ranges in one timezone. */
const props = defineProps<{
  /** API path of the hours, e.g. `/principals/me/hours`. */
  path: string
}>()

const { t } = useI18n()
const notify = useNotifyStore()

const loaded = ref(false)
const custom = ref(false)
const active = ref(false)
const timezone = ref(defaultHours().timezone)
const days = ref<DaySlots>(byDay(defaultHours().slots))
const busy = ref(false)
const error = ref('')

function show(state: HoursState): void {
  custom.value = state.custom
  active.value = state.hours !== null
  const shown = state.hours ?? defaultHours()
  timezone.value = shown.timezone
  days.value = byDay(shown.slots)
}

onMounted(async () => {
  try {
    show(await api.get<HoursState>(props.path))
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    loaded.value = true
  }
})

// the calendar's weekday names start on Sunday; the API's days on Monday
const dayName = (day: number): string => t(`calendar.weekdays.${String((day + 1) % 7)}`)
const zones = computed(() => timezones(timezone.value))
const problems = computed(() =>
  WEEKDAYS.flatMap((day) => (days.value[day] ?? []).map((range) => rangeProblem(range.start, range.end))).filter((problem) => problem !== ''),
)

function add(day: number): void {
  const ranges = days.value[day] ?? []
  ranges.push(ranges.length ? { start: '13:00', end: '17:00' } : { start: '08:00', end: '18:00' })
  days.value[day] = ranges
}

function remove(day: number, index: number): void {
  days.value[day]?.splice(index, 1)
}

async function save(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    const state = active.value
      ? await api.put<HoursState>(props.path, { timezone: timezone.value, slots: toSlots(days.value) })
      : await api.delete<HoursState>(props.path)
    show(state)
    notify.success(t('hours.saved'))
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <v-skeleton-loader v-if="!loaded" type="article" />
  <v-form v-else @submit.prevent="save">
    <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
    <v-alert v-if="custom" type="info" variant="tonal" class="mb-4" :text="t('hours.custom')" />
    <v-switch v-model="active" :label="t('hours.use')" color="primary" hide-details class="mb-2" />
    <template v-if="active">
      <v-autocomplete v-model="timezone" :items="zones" :label="t('hours.timezone')" density="compact" style="max-width: 360px" class="mb-2" />
      <v-table density="compact" class="hours-table mb-2">
        <tbody>
          <tr v-for="day in WEEKDAYS" :key="day">
            <th scope="row" class="hours-table__day">{{ dayName(day) }}</th>
            <td>
              <div class="d-flex flex-wrap ga-2 align-center py-1">
                <span v-if="!(days[day] ?? []).length" class="text-medium-emphasis">{{ t('hours.unavailable') }}</span>
                <div v-for="(range, index) in days[day] ?? []" :key="index" class="d-flex align-center ga-1">
                  <v-text-field
                    v-model="range.start"
                    density="compact"
                    hide-details
                    :aria-label="t('hours.from')"
                    :error="rangeProblem(range.start, range.end) !== ''"
                    placeholder="08:00"
                    style="width: 100px"
                  />
                  <span>–</span>
                  <v-text-field
                    v-model="range.end"
                    density="compact"
                    hide-details
                    :aria-label="t('hours.to')"
                    :error="rangeProblem(range.start, range.end) !== ''"
                    placeholder="18:00"
                    style="width: 100px"
                  />
                  <v-btn :icon="mdiClose" variant="text" size="small" :aria-label="t('common.remove')" @click="remove(day, index)" />
                </div>
                <v-btn :prepend-icon="mdiPlus" variant="text" size="small" @click="add(day)">{{ t('hours.add') }}</v-btn>
              </div>
            </td>
          </tr>
        </tbody>
      </v-table>
      <p v-if="problems.length" class="text-error text-body-2 mb-2">{{ t('hours.invalid') }}</p>
    </template>
    <v-btn type="submit" color="primary" :loading="busy" :disabled="active && problems.length > 0">{{ t('common.save') }}</v-btn>
  </v-form>
</template>

<style scoped>
.hours-table__day {
  width: 64px;
  font-weight: 500;
}
</style>
