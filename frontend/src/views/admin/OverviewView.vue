<script setup lang="ts">
import { mdiAccountMultiple, mdiBookAccount, mdiCalendar, mdiCalendarClock, mdiCardAccountDetails, mdiDoor } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { Statistics } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import StatTile from '@/components/StatTile.vue'
import { useFormat } from '@/composables/format'
import { useInstanceStore } from '@/stores/instance'

/** How much is stored on this instance. */
const { t } = useI18n()
const { number } = useFormat()
const instance = useInstanceStore()

const stats = ref<Statistics | null>(null)
const error = ref('')
onMounted(async () => {
  try {
    const [numbers] = await Promise.all([api.get<Statistics>('/statistics'), instance.load()])
    stats.value = numbers
  } catch (err) {
    error.value = errorMessage(err)
  }
})

const tiles = computed(() => {
  const value = stats.value
  if (!value) return []
  return [
    { key: 'users', icon: mdiAccountMultiple, value: value.users, hint: t('admin.overview.blocked', { n: number(value.blocked_users) }) },
    { key: 'resources', icon: mdiDoor, value: value.resources, hint: t('admin.overview.groups', { n: number(value.groups) }, value.groups) },
    { key: 'calendars', icon: mdiCalendar, value: value.calendars },
    { key: 'events', icon: mdiCalendarClock, value: value.events, hint: t('admin.overview.tasks', { n: number(value.tasks) }) },
    { key: 'addressbooks', icon: mdiBookAccount, value: value.addressbooks },
    { key: 'contacts', icon: mdiCardAccountDetails, value: value.contacts },
  ]
})
</script>

<template>
  <page-header :title="t('admin.overview.title')" :subtitle="t('admin.overview.subtitle', { version: instance.instance?.version ?? '' })" />
  <v-alert v-if="error" type="error" variant="tonal" :text="error" />
  <v-skeleton-loader v-else-if="!stats" type="card@3" />
  <v-row v-else>
    <v-col v-for="tile in tiles" :key="tile.key" cols="12" sm="6" lg="4">
      <stat-tile :label="t(`admin.overview.${tile.key}`)" :value="number(tile.value)" :icon="tile.icon" :hint="tile.hint" />
    </v-col>
  </v-row>
</template>
