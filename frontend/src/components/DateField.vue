<script setup lang="ts">
import { mdiCalendar } from '@mdi/js'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { parseIsoDate } from '@/composables/calendar'
import { isoDate } from '@/composables/format'

/** A date as `YYYY-MM-DD`, typed or picked; never in the notation of the browser's locale. */
const props = defineProps<{ label: string; optional?: boolean; disabled?: boolean }>()
const value = defineModel<string>({ required: true })

const { t } = useI18n()
const open = ref(false)
const picked = computed(() => parseIsoDate(value.value))

function rule(text: string): true | string {
  return (props.optional && !text) || parseIsoDate(text) !== null || t('common.isoDate')
}

function pick(date: unknown): void {
  if (date instanceof Date) value.value = isoDate(date)
  open.value = false
}
</script>

<template>
  <v-text-field v-model.trim="value" :label="label" :rules="[rule]" :disabled="disabled" placeholder="YYYY-MM-DD" maxlength="10" class="mono">
    <template #append-inner>
      <v-menu v-model="open" :close-on-content-click="false" location="bottom end">
        <template #activator="{ props: activator }">
          <v-btn v-bind="activator" :icon="mdiCalendar" variant="text" size="small" :disabled="disabled" :aria-label="t('common.pickDate')" />
        </template>
        <v-date-picker :model-value="picked" :first-day-of-week="1" show-adjacent-months hide-header @update:model-value="pick" />
      </v-menu>
    </template>
  </v-text-field>
</template>
