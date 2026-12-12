<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { FreeBusyLink } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import CopyField from '@/components/CopyField.vue'
import { useFormat } from '@/composables/format'
import { useNotifyStore } from '@/stores/notify'

/** The address that shows when an own calendar is busy, without an account. Off until the owner confirms a warning. */
const props = defineProps<{ id: string }>()

const { t } = useI18n()
const notify = useNotifyStore()
const { dateTime } = useFormat()

const link = ref<FreeBusyLink | null>(null)
const askOn = ref(false)
const askOff = ref(false)

async function load(): Promise<void> {
  link.value = null
  try {
    link.value = await api.get<FreeBusyLink>(`/collections/${props.id}/free-busy-link`)
  } catch (err) {
    notify.error(errorMessage(err))
  }
}
watch(() => props.id, load, { immediate: true })

async function switchOn(): Promise<void> {
  link.value = await api.put<FreeBusyLink>(`/collections/${props.id}/free-busy-link`)
}

async function switchOff(): Promise<void> {
  await api.delete(`/collections/${props.id}/free-busy-link`)
  notify.success(t('freeBusy.switchedOff'))
  await load()
}
</script>

<template>
  <v-card v-if="link" :title="t('freeBusy.title')">
    <v-card-text>
      <v-switch
        :model-value="link.enabled"
        :label="t('freeBusy.label')"
        color="warning"
        hide-details
        @update:model-value="link.enabled ? (askOff = true) : (askOn = true)"
      />
      <p class="text-medium-emphasis mb-2">{{ t('freeBusy.shown') }}</p>
      <p class="text-medium-emphasis">{{ t('freeBusy.notShown') }}</p>
      <template v-if="link.enabled">
        <v-alert type="warning" variant="tonal" class="mt-4" :text="t('freeBusy.active')" />
        <template v-if="link.url">
          <copy-field :value="link.url" :label="t('freeBusy.url')" class="mt-4" />
          <p class="text-body-2 mt-2">{{ t('freeBusy.once') }}</p>
        </template>
        <div v-else class="d-flex flex-wrap align-center ga-3 mt-4">
          <span class="text-medium-emphasis">{{ t('freeBusy.since', { date: dateTime(link.created_at) }) }}</span>
          <v-btn variant="tonal" @click="askOn = true">{{ t('freeBusy.renew') }}</v-btn>
        </div>
      </template>
    </v-card-text>
    <confirm-dialog
      v-model="askOn"
      :title="link.enabled ? t('freeBusy.renew') : t('freeBusy.confirmTitle')"
      :text="link.enabled ? t('freeBusy.renewText') : t('freeBusy.confirmText')"
      :confirm-label="link.enabled ? t('freeBusy.renew') : t('freeBusy.confirm')"
      color="warning"
      :action="switchOn"
    />
    <confirm-dialog
      v-model="askOff"
      :title="t('freeBusy.offTitle')"
      :text="t('freeBusy.offText')"
      :confirm-label="t('freeBusy.offTitle')"
      color="primary"
      :action="switchOff"
    />
  </v-card>
</template>
