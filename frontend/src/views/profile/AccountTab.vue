<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { useNotifyStore } from '@/stores/notify'
import { requiredLabel } from '@/composables/required'

const { t } = useI18n()
const auth = useAuthStore()
const notify = useNotifyStore()

const current = ref('')
const next = ref('')
const repeat = ref('')
const busy = ref(false)
const error = ref('')

const mismatch = computed(() => repeat.value !== '' && next.value !== repeat.value)

async function changePassword(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await api.put('/me/password', { current_password: current.value, new_password: next.value })
    current.value = next.value = repeat.value = ''
    notify.success(t('profile.password.changed'))
    await auth.refresh() // clears a password_change restriction
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <v-card-text>
    <v-row>
      <v-col cols="12" md="6">
        <v-list density="compact" class="pa-0">
          <v-list-item :title="t('profile.account.name')" :subtitle="auth.me?.full_name || '—'" class="px-0" />
          <v-list-item :title="t('profile.account.email')" :subtitle="auth.me?.email" class="px-0" />
          <v-list-item
            :title="t('profile.account.signedInWith')"
            :subtitle="t(`profile.account.authMethods.${auth.me?.auth_method ?? 'password'}`)"
            class="px-0"
          />
          <v-list-item :title="t('profile.account.permissions')" class="px-0">
            <div class="mt-1">
              <v-chip v-for="permission in auth.me?.permissions ?? []" :key="permission" size="small" class="mr-1 mb-1">{{
                t(`permissions.${permission.replace('.', '_')}`)
              }}</v-chip>
              <span v-if="!auth.me?.permissions.length" class="text-medium-emphasis">{{ t('common.none') }}</span>
            </div>
          </v-list-item>
        </v-list>
      </v-col>

      <v-col cols="12" md="6">
        <h2 class="text-subtitle-1 font-weight-medium mb-2">{{ t('profile.password.title') }}</h2>
        <p class="text-body-2 text-medium-emphasis mb-4">{{ t('profile.password.policy') }}</p>
        <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
        <v-form @submit.prevent="changePassword">
          <!-- hidden username field so password managers file the new password under the right account -->
          <input type="text" name="username" autocomplete="username" :value="auth.me?.email" hidden readonly />
          <v-text-field v-model="current" :label="requiredLabel(t('profile.password.current'))" type="password" autocomplete="current-password" class="mb-2" />
          <v-text-field v-model="next" :label="requiredLabel(t('profile.password.new'))" type="password" autocomplete="new-password" class="mb-2" />
          <v-text-field
            v-model="repeat"
            :label="requiredLabel(t('profile.password.repeat'))"
            type="password"
            autocomplete="new-password"
            :error-messages="mismatch ? [t('profile.password.mismatch')] : []"
            class="mb-2"
          />
          <v-btn type="submit" color="primary" :loading="busy" :disabled="!current || !next || next !== repeat">{{ t('profile.password.submit') }}</v-btn>
        </v-form>
      </v-col>
    </v-row>
  </v-card-text>
</template>
