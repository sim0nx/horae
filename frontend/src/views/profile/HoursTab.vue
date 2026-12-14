<script setup lang="ts">
import { useI18n } from 'vue-i18n'

import HoursEditor from '@/components/HoursEditor.vue'

/** The caller's working hours: outside them others see "unavailable"; invitations still arrive. */
const { t } = useI18n()
</script>

<template>
  <v-card-text>
    <p class="text-medium-emphasis mb-1">{{ t('hours.profileIntro') }}</p>
    <p class="text-medium-emphasis mb-4">{{ t('hours.profileInvitations') }}</p>
    <hours-editor path="/principals/me/hours" />
  </v-card-text>
</template>
