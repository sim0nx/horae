<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import { useAuthStore } from '@/stores/auth'
import PageHeader from '@/components/PageHeader.vue'

import AccountTab from './AccountTab.vue'
import ApiKeysTab from './ApiKeysTab.vue'
import DevicesTab from './DevicesTab.vue'
import HoursTab from './HoursTab.vue'
import SecurityTab from './SecurityTab.vue'
import SessionsTab from './SessionsTab.vue'

const TABS = ['account', 'hours', 'devices', 'apiKeys', 'security', 'sessions'] as const
type Tab = (typeof TABS)[number]

const { t } = useI18n()
const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

// a restricted session can only fix the restriction; devices and their passwords need a full session
const available = computed<readonly Tab[]>(() => (auth.restriction ? ['account', 'security', 'sessions'] : TABS))

const tab = computed<Tab>({
  get: () => {
    const value = route.query.tab as Tab
    return available.value.includes(value) ? value : 'account'
  },
  set: (value) => void router.replace({ query: { tab: value } }),
})
</script>

<template>
  <page-header :title="t('profile.title')" :subtitle="t('profile.subtitle')" />
  <v-card>
    <v-tabs v-model="tab" color="primary" show-arrows>
      <v-tab v-for="name in available" :key="name" :value="name">{{ t(`profile.tabs.${name}`) }}</v-tab>
    </v-tabs>
    <v-divider />
    <v-tabs-window v-model="tab">
      <v-tabs-window-item value="account"><account-tab /></v-tabs-window-item>
      <v-tabs-window-item v-if="available.includes('hours')" value="hours"><hours-tab /></v-tabs-window-item>
      <v-tabs-window-item v-if="available.includes('devices')" value="devices"><devices-tab /></v-tabs-window-item>
      <v-tabs-window-item value="security"><security-tab /></v-tabs-window-item>
      <v-tabs-window-item v-if="available.includes('apiKeys')" value="apiKeys"><api-keys-tab /></v-tabs-window-item>
      <v-tabs-window-item value="sessions"><sessions-tab /></v-tabs-window-item>
    </v-tabs-window>
  </v-card>
</template>
