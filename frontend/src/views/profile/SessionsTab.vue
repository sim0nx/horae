<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { SessionInfo } from '@/api/types'
import { useFormat } from '@/composables/format'
import { useNotifyStore } from '@/stores/notify'

const { t } = useI18n()
const notify = useNotifyStore()
const { dateTime } = useFormat()

const sessions = ref<SessionInfo[]>([])
const loading = ref(false)

const headers = computed(() => [
  { title: t('profile.sessions.columns.client'), key: 'user_agent', sortable: false },
  { title: t('profile.sessions.columns.ip'), key: 'ip' },
  { title: t('profile.sessions.columns.method'), key: 'auth_method' },
  { title: t('profile.sessions.columns.created'), key: 'created_at' },
  { title: t('profile.sessions.columns.lastSeen'), key: 'last_seen_at' },
  { title: t('profile.sessions.columns.expires'), key: 'expires_at' },
  { title: '', key: 'actions', sortable: false, align: 'end' as const },
])

async function load(): Promise<void> {
  loading.value = true
  try {
    sessions.value = await api.get<SessionInfo[]>('/me/sessions')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    loading.value = false
  }
}

async function revoke(session: SessionInfo): Promise<void> {
  try {
    await api.delete(`/me/sessions/${session.id}`)
    sessions.value = sessions.value.filter((item) => item.id !== session.id)
    notify.success(t('profile.sessions.revoked'))
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

onMounted(load)
</script>

<template>
  <v-card-text>
    <p class="text-medium-emphasis mb-4">{{ t('profile.sessions.intro') }}</p>
    <v-data-table :headers="headers" :items="sessions" :loading="loading" item-value="id" density="comfortable">
      <template #[`item.user_agent`]="{ item }">
        <div class="ua text-truncate" :title="item.user_agent ?? ''">{{ item.user_agent ?? '—' }}</div>
        <v-chip v-if="item.current" size="x-small" color="primary" class="mt-1">{{ t('profile.sessions.current') }}</v-chip>
      </template>
      <template #[`item.ip`]="{ value }">{{ value ?? '—' }}</template>
      <template #[`item.auth_method`]="{ value }">{{ t(`profile.account.authMethods.${value}`) }}</template>
      <template #[`item.created_at`]="{ value }">{{ dateTime(value) }}</template>
      <template #[`item.last_seen_at`]="{ value }">{{ dateTime(value) }}</template>
      <template #[`item.expires_at`]="{ value }">{{ dateTime(value) }}</template>
      <template #[`item.actions`]="{ item }">
        <v-btn v-if="!item.current" variant="text" color="error" size="small" @click="revoke(item)">{{ t('profile.sessions.revoke') }}</v-btn>
      </template>
    </v-data-table>
  </v-card-text>
</template>

<style scoped>
.ua {
  max-width: 28rem;
}
</style>
