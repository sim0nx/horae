<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import DateField from '@/components/DateField.vue'
import { formatRule, FREQUENCIES, parseRule, type SimpleRule, type StartForm, WEEKDAYS } from '@/composables/recurrence'

/** A recurrence rule: usual ones as a form, others as RFC 5545 text. */
const props = defineProps<{ form: StartForm; disabled?: boolean }>()
const rule = defineModel<string>({ required: true })

const { t } = useI18n()
type Choice = 'once' | 'custom' | (typeof FREQUENCIES)[number]
type Ending = 'never' | 'until' | 'count'

const simple = ref<SimpleRule>({ frequency: 'WEEKLY', interval: 1, weekdays: [], count: null, until: null })
const choice = ref<Choice>('once')
const ending = ref<Ending>('never')
let written: string | null = null

watch(
  rule,
  (text) => {
    if (text === written) return
    const parsed = text ? parseRule(text) : null
    if (parsed) simple.value = parsed
    choice.value = !text ? 'once' : parsed ? parsed.frequency : 'custom'
    ending.value = parsed?.count ? 'count' : parsed?.until ? 'until' : 'never'
  },
  { immediate: true },
)

const choices = computed(() => (['once', ...FREQUENCIES, 'custom'] as const).map((value) => ({ value, title: t(`calendar.repeat.${value}`) })))
const endings = computed(() => (['never', 'until', 'count'] as const).map((value) => ({ value, title: t(`calendar.repeat.ending.${value}`) })))

function write(): void {
  if (choice.value === 'custom') return
  if (choice.value === 'once') written = ''
  else {
    written = formatRule(
      {
        frequency: choice.value,
        interval: Math.max(1, simple.value.interval || 1),
        weekdays: simple.value.weekdays,
        count: ending.value === 'count' ? Math.max(1, simple.value.count ?? 10) : null,
        until: ending.value === 'until' && simple.value.until ? simple.value.until : null,
      },
      props.form,
    )
  }
  rule.value = written
}
// a rule is only rewritten when something in the form changed: opening an event must not alter it
function change(): void {
  write()
}
watch(
  () => props.form,
  () => {
    if (choice.value !== 'once' && ending.value === 'until') write()
  },
)
</script>

<template>
  <div class="d-flex flex-wrap ga-2">
    <v-select
      v-model="choice"
      :items="choices"
      :label="t('calendar.repeat.label')"
      :disabled="disabled"
      hide-details
      style="min-width: 160px"
      @update:model-value="change"
    />
    <template v-if="choice !== 'once' && choice !== 'custom'">
      <v-text-field
        v-model.number="simple.interval"
        type="number"
        min="1"
        max="999"
        :label="t('calendar.repeat.interval')"
        :disabled="disabled"
        hide-details
        style="max-width: 110px"
        @update:model-value="change"
      />
      <v-select
        v-model="ending"
        :items="endings"
        :label="t('calendar.repeat.ends')"
        :disabled="disabled"
        hide-details
        style="min-width: 130px"
        @update:model-value="change"
      />
      <v-text-field
        v-if="ending === 'count'"
        v-model.number="simple.count"
        type="number"
        min="1"
        max="9999"
        :label="t('calendar.repeat.times')"
        :disabled="disabled"
        hide-details
        style="max-width: 110px"
        @update:model-value="change"
      />
      <div v-if="ending === 'until'" style="min-width: 190px">
        <date-field
          :model-value="simple.until ?? ''"
          :label="t('calendar.repeat.until')"
          :disabled="disabled"
          @update:model-value="(value) => ((simple.until = value || null), change())"
        />
      </div>
    </template>
    <v-text-field
      v-if="choice === 'custom'"
      v-model.trim="rule"
      :label="t('calendar.repeat.rule')"
      placeholder="FREQ=MONTHLY;BYDAY=-1FR"
      :disabled="disabled"
      hide-details
      class="mono"
      style="min-width: 320px"
    />
  </div>
  <v-chip-group v-if="choice === 'WEEKLY'" v-model="simple.weekdays" multiple :disabled="disabled" selected-class="text-primary" @update:model-value="change">
    <v-chip v-for="day in WEEKDAYS" :key="day" :value="day" size="small" filter>{{ t(`calendar.repeat.days.${day}`) }}</v-chip>
  </v-chip-group>
</template>
