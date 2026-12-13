<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { CollectionKind, CollectionPage } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import { useFormat } from '@/composables/format'
import { useNotifyStore } from '@/stores/notify'

/** Every calendar and address book: settings and sharing, not what is in them. */
const { t } = useI18n()
const notify = useNotifyStore()
const { number, dateTime } = useFormat()

const query = ref('')
const kind = ref<CollectionKind | null>(null)
const kinds = computed(() => [
  { value: null, title: t('collections.allKinds') },
  ...(['calendar', 'addressbook'] as const).map((value) => ({ value, title: t(`collections.kinds.${value}`) })),
])
/** At most one column; without one the server orders by owner, kind and name. */
const sortBy = ref<{ key: string; order?: boolean | 'asc' | 'desc' }[]>([])
const page = ref(1)
const size = ref(25)
const result = ref<CollectionPage>({ items: [], total: 0 })
const loading = ref(false)

const headers = computed(() =>
  (
    [
      ['owner', t('collections.owner')],
      ['display_name', t('collections.name')],
      ['kind', t('collections.kind')],
      ['items', t('collections.size')],
      ['updated_at', t('collections.updated')],
    ] as const
  ).map(([key, title]) => ({ key, title, align: key === 'items' ? ('end' as const) : ('start' as const) })),
)

let latest = 0
async function load(): Promise<void> {
  const request = ++latest
  loading.value = true
  try {
    const found = await api.get<CollectionPage>('/collections/all', {
      query: {
        q: query.value.trim(),
        kind: kind.value,
        sort: sortBy.value[0]?.key,
        descending: sortBy.value[0]?.order === 'desc',
        offset: (page.value - 1) * size.value,
        limit: size.value,
      },
    })
    if (request === latest) result.value = found
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    if (request === latest) loading.value = false
  }
}
watch([page, size, sortBy], load, { immediate: true })
watch(kind, () => {
  if (page.value === 1) void load()
  else page.value = 1
})
let timer: ReturnType<typeof setTimeout> | undefined
watch(query, () => {
  clearTimeout(timer)
  timer = setTimeout(() => {
    if (page.value === 1) void load()
    else page.value = 1
  }, 250)
})
</script>

<template>
  <page-header :title="t('admin.collections.title')" :subtitle="t('admin.collections.subtitle')" />
  <div class="d-flex flex-wrap ga-2 mb-4">
    <v-text-field v-model="query" :label="t('admin.search')" hide-details style="min-width: 220px; max-width: 420px" />
    <v-select v-model="kind" :items="kinds" :label="t('collections.kind')" hide-details style="min-width: 190px; max-width: 240px" />
  </div>
  <v-card>
    <v-data-table-server
      v-model:page="page"
      v-model:items-per-page="size"
      v-model:sort-by="sortBy"
      :headers="headers"
      :items="result.items"
      :items-length="result.total"
      :loading="loading"
      item-value="id"
    >
      <template #[`item.owner`]="{ item }"
        >{{ item.owner.display_name }} <span class="text-medium-emphasis text-caption">{{ t(`principals.kinds.${item.owner.kind}`) }}</span></template
      >
      <template #[`item.display_name`]="{ item }"
        ><router-link :to="{ name: 'collection', params: { id: item.id } }">{{ item.display_name }}</router-link></template
      >
      <template #[`item.kind`]="{ item }">{{ t(`collections.kinds.${item.kind}`) }}</template>
      <template #[`item.items`]="{ item }"
        ><span class="mono">{{ number(item.items) }}</span></template
      >
      <template #[`item.updated_at`]="{ item }">{{ dateTime(item.updated_at) }}</template>
    </v-data-table-server>
  </v-card>
</template>
