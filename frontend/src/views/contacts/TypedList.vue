<script setup lang="ts">
import { mdiClose, mdiPlus } from '@mdi/js'
import { useI18n } from 'vue-i18n'

import type { TypedValue } from '@/api/types'

/** E-mail addresses, telephone numbers or web pages, each with its type. */
defineProps<{ label: string; types: string[]; inputType?: string }>()
const rows = defineModel<TypedValue[]>({ required: true })

const { t } = useI18n()
const KNOWN = ['', 'work', 'home', 'cell', 'fax']
const title = (type: string): string => (KNOWN.includes(type) ? t(`contacts.types.${type || 'none'}`) : type)
</script>

<template>
  <div v-for="(row, index) in rows" :key="index" class="d-flex ga-2 align-start mb-2">
    <v-text-field v-model.trim="row.value" :type="inputType" :label="label" maxlength="500" density="compact" hide-details />
    <v-select
      v-model="row.type"
      :items="[...new Set(['', ...types, row.type])].map((value) => ({ value, title: title(value) }))"
      :aria-label="t('contacts.type')"
      density="compact"
      hide-details
      style="max-width: 130px"
    />
    <v-btn :icon="mdiClose" variant="text" size="small" :aria-label="t('common.remove')" @click="rows.splice(index, 1)" />
  </div>
  <v-btn variant="text" size="small" :prepend-icon="mdiPlus" class="mb-3" @click="rows.push({ value: '', type: types[0] ?? '' })">{{ label }}</v-btn>
</template>
