<script setup lang="ts">
import { useI18n } from 'vue-i18n'

import CopyField from '@/components/CopyField.vue'

/** Shows a generated one-time password once. */
defineProps<{ password: string | null; title: string }>()
const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
</script>

<template>
  <v-dialog :model-value="password !== null" max-width="560" persistent>
    <v-card :title="title">
      <v-card-text>
        <v-alert type="warning" variant="tonal" class="mb-4" :text="t('admin.users.passwordOnce')" />
        <copy-field :value="password ?? ''" :label="t('admin.users.password')" />
      </v-card-text>
      <v-card-actions>
        <v-spacer />
        <v-btn color="primary" @click="emit('close')">{{ t('common.close') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>
