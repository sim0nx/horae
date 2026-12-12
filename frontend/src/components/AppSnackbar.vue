<script setup lang="ts">
import { mdiAlertCircleOutline, mdiCheckCircleOutline, mdiInformationOutline } from '@mdi/js'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import { useNotifyStore } from '@/stores/notify'

const { t } = useI18n()
const notify = useNotifyStore()

const ICONS: Record<string, string> = { error: mdiAlertCircleOutline, success: mdiCheckCircleOutline }
const icon = computed(() => (notify.color in ICONS ? ICONS[notify.color] : mdiInformationOutline))
</script>

<template>
  <v-snackbar
    v-model="notify.visible"
    :color="notify.color"
    variant="outlined"
    class="app-snackbar"
    :timeout="notify.color === 'error' ? 8000 : 4000"
    location="bottom right"
  >
    <div class="d-flex align-center ga-3">
      <v-icon :icon="icon" size="20" />
      <span class="text-body-2">{{ notify.text }}</span>
    </div>
    <template #actions>
      <v-btn variant="text" size="small" @click="notify.visible = false">{{ t('common.close') }}</v-btn>
    </template>
  </v-snackbar>
</template>

<style scoped>
.app-snackbar :deep(.v-snackbar__wrapper) {
  background: rgb(var(--v-theme-surface)) !important;
  border-width: 1px;
}
</style>
