<script setup lang="ts">
import { mdiAccount, mdiAccountGroup, mdiDoor, mdiPackageVariantClosed, mdiRobot } from '@mdi/js'
import { nextTick, onScopeDispose, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api } from '@/api/client'
import type { DavPrincipal, PrincipalKind } from '@/api/types'

/** Finds people, groups, rooms and resources by name or address. */
const props = defineProps<{ label: string; kinds?: PrincipalKind[]; exclude?: string[]; density?: 'compact' | 'comfortable' }>()
const chosen = defineModel<DavPrincipal | null>({ required: true })

const { t } = useI18n()
const icons: Record<PrincipalKind, string> = {
  individual: mdiAccount,
  group: mdiAccountGroup,
  room: mdiDoor,
  resource: mdiPackageVariantClosed,
  service: mdiRobot,
}

const query = ref('')
const found = ref<DavPrincipal[]>([])
let timer: ReturnType<typeof setTimeout> | undefined
let latest = 0

watch(query, (text) => {
  clearTimeout(timer)
  timer = setTimeout(() => void search(text.trim()), 200)
})
// When the parent takes the choice and clears it, to add another one, a fresh field is shown: Vuetify keeps the text of
// the last choice as long as the field has the focus.
const round = ref(0)
async function choose(value: DavPrincipal | null): Promise<void> {
  chosen.value = value
  await nextTick()
  if (value !== null && chosen.value === null) round.value += 1
}
onScopeDispose(() => {
  clearTimeout(timer)
})

async function search(text: string): Promise<void> {
  if (chosen.value && text === chosen.value.display_name) return
  const request = ++latest
  try {
    const rows = await api.get<DavPrincipal[]>('/principals', { query: { q: text, kind: props.kinds, limit: 20 } })
    if (request === latest) found.value = rows.filter((row) => !props.exclude?.includes(row.id))
  } catch {
    if (request === latest) found.value = []
  }
}
</script>

<template>
  <v-autocomplete
    :key="round"
    v-model:search="query"
    :model-value="chosen"
    :autofocus="round > 0"
    :items="found"
    item-title="display_name"
    item-value="id"
    return-object
    no-filter
    clearable
    :density="density ?? 'comfortable'"
    :label="label"
    @focus="search('')"
    @update:model-value="choose"
  >
    <template #item="{ props: row, item }">
      <v-list-item
        v-bind="row"
        :prepend-icon="icons[item.kind]"
        :title="item.display_name"
        :subtitle="[t(`principals.kinds.${item.kind}`), item.email].filter(Boolean).join(' · ')"
      />
    </template>
  </v-autocomplete>
</template>
