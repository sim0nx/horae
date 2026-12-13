<script setup lang="ts">
import { mdiKey } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { MyPrincipal } from '@/api/types'
import CopyField from '@/components/CopyField.vue'
import { useAuthStore } from '@/stores/auth'
import { useInstanceStore } from '@/stores/instance'

/** How to connect a phone, tablet or desktop application. */
const { t } = useI18n()
const auth = useAuthStore()
const store = useInstanceStore()

const me = ref<MyPrincipal | null>(null)
const error = ref('')
const CLIENTS = ['davx5', 'apple', 'thunderbird', 'gnome', 'other'] as const

onMounted(async () => {
  try {
    const [principal] = await Promise.all([api.get<MyPrincipal>('/principals/me'), store.load()])
    me.value = principal
  } catch (err) {
    error.value = errorMessage(err)
  }
})

const server = computed(() => store.instance?.dav_url ?? '')
const absolute = (path: string | undefined): string => (path && server.value ? new URL(path, server.value).href : '')
</script>

<template>
  <v-card-text>
    <p class="text-medium-emphasis mb-4">{{ t('setup.subtitle') }}</p>
    <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
    <v-skeleton-loader v-if="!server && !error" type="card" />
    <v-row v-if="server">
      <v-col cols="12" lg="6">
        <v-card :title="t('setup.account')">
          <v-card-text>
            <copy-field :value="server" :label="t('setup.server')" class="mb-4" />
            <copy-field :value="auth.me?.email ?? ''" :label="t('setup.user')" class="mb-4" />
            <v-alert type="info" variant="tonal" :text="t(store.instance?.account_password ? 'setup.passwordEither' : 'setup.passwordApp')" class="mb-4" />
            <v-btn color="primary" :prepend-icon="mdiKey" :to="{ name: 'profile', query: { tab: 'apiKeys' } }">{{ t('setup.createPassword') }}</v-btn>
          </v-card-text>
        </v-card>
      </v-col>
      <v-col cols="12" lg="6">
        <v-card :title="t('setup.clients')">
          <v-expansion-panels variant="accordion" flat>
            <v-expansion-panel v-for="client in CLIENTS" :key="client" :title="t(`setup.client.${client}.name`)">
              <template #text>
                <p class="setup__steps">{{ t(`setup.client.${client}.steps`) }}</p>
                <template v-if="client === 'other'">
                  <copy-field :value="absolute(me?.calendar_home)" :label="t('setup.calendarHome')" class="mt-4" />
                  <copy-field :value="absolute(me?.addressbook_home)" :label="t('setup.addressbookHome')" class="mt-4" />
                </template>
              </template>
            </v-expansion-panel>
          </v-expansion-panels>
        </v-card>
      </v-col>
    </v-row>
  </v-card-text>
</template>

<style scoped>
.setup__steps {
  white-space: pre-line;
}
</style>
