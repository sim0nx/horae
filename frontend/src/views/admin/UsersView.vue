<script setup lang="ts">
import { mdiMagnify, mdiPlus } from '@mdi/js'
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import type { Role, User, UserList } from '@/api/types'
import PasswordOnce from '@/components/PasswordOnce.vue'
import { useFormat } from '@/composables/format'
import { generatePassword } from '@/composables/password'
import { useNotifyStore } from '@/stores/notify'
import { requiredLabel } from '@/composables/required'
import NameAvatar from '@/components/NameAvatar.vue'
import PageHeader from '@/components/PageHeader.vue'

const { t } = useI18n()
const notify = useNotifyStore()
const router = useRouter()
const { dateTime } = useFormat()

const users = ref<User[]>([])
const total = ref(0)
const page = ref(1)
const itemsPerPage = ref(25)
const search = ref('')
const loading = ref(false)
const roles = ref<Role[]>([])

const headers = computed(() => [
  { title: t('admin.users.email'), key: 'email', sortable: false },
  { title: t('admin.users.fullName'), key: 'full_name', sortable: false },
  { title: t('admin.users.roles'), key: 'roles', sortable: false },
  { title: t('admin.users.status'), key: 'status', sortable: false },
  { title: t('admin.lastSeen'), key: 'last_seen_at', sortable: false },
])

let debounce: ReturnType<typeof setTimeout> | undefined

async function load(): Promise<void> {
  loading.value = true
  try {
    const result = await api.get<UserList>('/users', {
      query: { q: search.value.trim() || null, offset: (page.value - 1) * itemsPerPage.value, limit: itemsPerPage.value },
    })
    users.value = result.items
    total.value = result.total
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    loading.value = false
  }
}

watch([page, itemsPerPage], load, { immediate: true })
watch(search, () => {
  clearTimeout(debounce)
  debounce = setTimeout(() => {
    page.value = 1
    void load()
  }, 300)
})

onMounted(async () => {
  try {
    roles.value = await api.get<Role[]>('/roles')
  } catch {
    roles.value = []
  }
})

// --- create ----------------------------------------------------------------------------------------------------------
const createOpen = ref(false)
const email = ref('')
const fullName = ref('')
const roleIds = ref<string[]>([])
const withPassword = ref(true)
const allowOidc = ref(true)
const otpRequired = ref(false)
const createBusy = ref(false)
const createError = ref('')
const shownPassword = ref<string | null>(null)
const createdId = ref<string | null>(null)

function openCreate(): void {
  email.value = ''
  fullName.value = ''
  roleIds.value = roles.value.filter((role) => role.name === 'user').map((role) => role.id)
  withPassword.value = true
  allowOidc.value = true
  otpRequired.value = false
  createError.value = ''
  createOpen.value = true
}

async function create(): Promise<void> {
  createBusy.value = true
  createError.value = ''
  const password = withPassword.value ? generatePassword() : null
  try {
    const user = await api.post<User>('/users', {
      email: email.value.trim(),
      full_name: fullName.value.trim(),
      password,
      must_change_password: true,
      role_ids: roleIds.value,
      allow_password: withPassword.value,
      allow_oidc: allowOidc.value,
      otp_required: otpRequired.value,
    })
    createOpen.value = false
    notify.success(t('admin.users.created', { email: user.email }))
    createdId.value = user.id
    if (password) shownPassword.value = password
    else await router.push({ name: 'user', params: { id: user.id } })
  } catch (err) {
    createError.value = errorMessage(err)
  } finally {
    createBusy.value = false
  }
}

async function passwordShown(): Promise<void> {
  shownPassword.value = null
  if (createdId.value) await router.push({ name: 'user', params: { id: createdId.value } })
}
</script>

<template>
  <page-header :title="t('admin.users.title')" :subtitle="t('admin.users.subtitle')">
    <template #actions>
      <v-btn color="primary" :prepend-icon="mdiPlus" @click="openCreate">{{ t('admin.users.create') }}</v-btn>
    </template>
  </page-header>

  <v-card>
    <v-card-text class="pb-0">
      <v-text-field
        v-model="search"
        :label="t('admin.search')"
        :prepend-inner-icon="mdiMagnify"
        density="compact"
        clearable
        hide-details
        style="max-width: 360px"
      />
      <p class="text-caption text-medium-emphasis mt-2">{{ t('admin.users.pendingHint') }}</p>
    </v-card-text>
    <v-data-table-server
      v-model:page="page"
      v-model:items-per-page="itemsPerPage"
      :headers="headers"
      :items="users"
      :items-length="total"
      :loading="loading"
      :no-data-text="t('admin.users.none')"
      item-value="id"
      hover
      @click:row="(_event: unknown, { item }: { item: User }) => router.push({ name: 'user', params: { id: item.id } })"
    >
      <template #[`item.email`]="{ item }">
        <span class="d-inline-flex align-center ga-3">
          <name-avatar :name="item.full_name || item.email" :size="30" />
          <router-link :to="{ name: 'user', params: { id: item.id } }" class="font-weight-medium">{{ item.email }}</router-link>
        </span>
      </template>
      <template #[`item.roles`]="{ value }">
        <v-chip v-for="role in value" :key="role.id" size="small" class="mr-1">{{ role.name }}</v-chip>
      </template>
      <template #[`item.status`]="{ value }">
        <v-chip size="small" :color="value === 'active' ? 'success' : 'warning'" variant="tonal">{{ t(`admin.status.${value}`) }}</v-chip>
      </template>
      <template #[`item.last_seen_at`]="{ value }">{{ dateTime(value) }}</template>
    </v-data-table-server>
  </v-card>

  <v-dialog v-model="createOpen" max-width="560">
    <v-card :title="t('admin.users.create')">
      <v-form @submit.prevent="create">
        <v-card-text>
          <v-alert v-if="createError" type="error" variant="tonal" class="mb-4" :text="createError" />
          <v-text-field v-model="email" :label="requiredLabel(t('admin.users.email'))" type="email" autocomplete="off" autofocus class="mb-2" />
          <v-text-field v-model="fullName" :label="requiredLabel(t('admin.users.fullName'))" autocomplete="off" class="mb-2" />
          <v-select v-model="roleIds" :items="roles" item-title="name" item-value="id" :label="t('admin.users.roles')" multiple chips closable-chips />
          <v-switch v-model="withPassword" :label="t('admin.users.withPassword')" color="primary" hide-details />
          <v-switch v-model="allowOidc" :label="t('admin.users.allowOidc')" color="primary" hide-details />
          <v-switch v-model="otpRequired" :label="t('admin.users.otpRequired')" color="primary" hide-details />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="createOpen = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="createBusy" :disabled="!email.trim() || !fullName.trim()">{{ t('common.create') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>

  <password-once :password="shownPassword" :title="t('admin.users.created', { email })" @close="passwordShown" />
</template>
