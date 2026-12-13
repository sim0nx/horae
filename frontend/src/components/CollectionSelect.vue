<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { Collection } from '@/api/types'
import { colorOf } from '@/composables/calendar'

/** Chooses a calendar or address book; says whose it is, because many are called the same. Own ones come first. */
const props = defineProps<{ items: Collection[]; label: string; allLabel?: string }>()
const chosen = defineModel<string | null>({ required: true })

const { t } = useI18n()
const whose = (item: Collection): string => (item.is_owner ? t('collections.mine') : t('collections.ofOwner', { name: item.owner.display_name }))
const rows = computed(() => [
  ...(props.allLabel === undefined ? [] : [{ value: null, title: props.allLabel, whose: '', color: '' }]),
  ...[...props.items]
    .sort(
      (a, b) =>
        Number(b.is_owner) - Number(a.is_owner) || a.owner.display_name.localeCompare(b.owner.display_name) || a.display_name.localeCompare(b.display_name),
    )
    .map((item) => ({ value: item.id, title: item.display_name, whose: whose(item), color: colorOf(item) })),
])
</script>

<template>
  <v-select v-model="chosen" :items="rows" :label="label">
    <template #selection="{ item }">
      <span class="d-inline-flex align-center ga-2 collection-select__chosen">
        <span v-if="item.color" class="side-item__color" :style="{ background: item.color }" />
        <span class="text-truncate">{{ item.title }}</span>
        <span v-if="item.whose" class="text-medium-emphasis text-no-wrap">· {{ item.whose }}</span>
      </span>
    </template>
    <template #item="{ props: row, item }">
      <v-list-item v-bind="row" :title="item.title" :subtitle="item.whose || undefined">
        <template v-if="item.color" #prepend><span class="side-item__color mr-4" :style="{ background: item.color }" /></template>
      </v-list-item>
    </template>
  </v-select>
</template>

<style scoped>
.collection-select__chosen {
  min-width: 0;
}
</style>
