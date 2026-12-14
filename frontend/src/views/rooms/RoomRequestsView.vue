<script setup lang="ts">
import { mdiCheck, mdiClose, mdiDoorClosed, mdiRepeat } from '@mdi/js'
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import type { RoomRequest } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import PageHeader from '@/components/PageHeader.vue'
import { isoDateTime } from '@/composables/format'
import { useNotifyStore } from '@/stores/notify'

/** Requests to rooms that wait for one of their managers: outside the room's hours, or rooms that never answer alone. */
const { t } = useI18n()
const route = useRoute()
const notify = useNotifyStore()

const requests = ref<RoomRequest[]>([])
const loading = ref(true)
const busy = ref<string | null>(null)

async function load(): Promise<void> {
  loading.value = true
  try {
    requests.value = await api.get<RoomRequest[]>('/room-requests')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    loading.value = false
  }
}
onMounted(load)

async function answer(request: RoomRequest, accept: boolean): Promise<void> {
  busy.value = request.id
  try {
    await api.post(`/room-requests/${request.id}/answer`, { accept })
    notify.success(t(accept ? 'roomRequests.accepted' : 'roomRequests.declined', { name: request.room_name }))
    await load()
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    busy.value = null
  }
}

const when = (request: RoomRequest): string => `${isoDateTime(new Date(request.start))} – ${isoDateTime(new Date(request.end)).slice(-5)}`
const organizer = (request: RoomRequest): string => request.organizer_name || request.organizer.replace(/^mailto:/i, '')
</script>

<template>
  <page-header :title="t('roomRequests.title')" :subtitle="t('roomRequests.subtitle')" />
  <v-skeleton-loader v-if="loading && !requests.length" type="list-item-two-line@3" />
  <empty-state v-else-if="!requests.length" :icon="mdiDoorClosed" :title="t('roomRequests.none')" :text="t('roomRequests.noneText')" />
  <v-card v-else>
    <v-list lines="three">
      <v-list-item
        v-for="request in requests"
        :key="request.id"
        :active="route.query.request === request.id"
        color="primary"
        :title="request.summary || t('roomRequests.untitled')"
      >
        <template #subtitle>
          <div>
            <strong>{{ request.room_name }}</strong> · {{ when(request) }}
            <v-icon v-if="request.recurring" :icon="mdiRepeat" size="small" :title="t('roomRequests.recurring')" />
          </div>
          <div>{{ t('roomRequests.from', { name: organizer(request) }) }}</div>
        </template>
        <template #append>
          <div class="d-flex ga-2">
            <v-btn color="primary" variant="tonal" :prepend-icon="mdiCheck" :loading="busy === request.id" @click="answer(request, true)">{{
              t('roomRequests.accept')
            }}</v-btn>
            <v-btn variant="text" :prepend-icon="mdiClose" :disabled="busy === request.id" @click="answer(request, false)">{{
              t('roomRequests.decline')
            }}</v-btn>
          </div>
        </template>
      </v-list-item>
    </v-list>
  </v-card>
</template>
