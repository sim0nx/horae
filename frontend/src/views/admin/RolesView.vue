<script setup lang="ts">
import { mdiDelete, mdiPencil, mdiPlus } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import { GLOBAL_PERMISSIONS, type GlobalPermission, type Role } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import { useAuthStore } from '@/stores/auth'
import { useNotifyStore } from '@/stores/notify'
import { requiredLabel } from '@/composables/required'
import PageHeader from '@/components/PageHeader.vue'

const { t } = useI18n()
const auth = useAuthStore()
const notify = useNotifyStore()

const roles = ref<Role[]>([])
const loading = ref(false)

const headers = computed(() => [
  { title: t('admin.roles.name'), key: 'name' },
  { title: t('admin.roles.description'), key: 'description', sortable: false },
  { title: t('admin.roles.permissions'), key: 'permissions', sortable: false },
  { title: '', key: 'actions', sortable: false, align: 'end' as const },
])

async function load(): Promise<void> {
  loading.value = true
  try {
    roles.value = await api.get<Role[]>('/roles')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    loading.value = false
  }
}

onMounted(load)

// --- create / edit ---------------------------------------------------------------------------------------------------
const editOpen = ref(false)
const editing = ref<Role | null>(null)
const name = ref('')
const description = ref('')
const permissions = ref<GlobalPermission[]>([])
const busy = ref(false)
const error = ref('')

function openEdit(role: Role | null): void {
  editing.value = role
  name.value = role?.name ?? ''
  description.value = role?.description ?? ''
  permissions.value = [...(role?.permissions ?? [])]
  error.value = ''
  editOpen.value = true
}

async function save(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    const body: Record<string, unknown> = { description: description.value, permissions: permissions.value }
    if (!editing.value?.builtin) body.name = name.value.trim()
    if (editing.value) await api.patch(`/roles/${editing.value.id}`, body)
    else await api.post('/roles', body)
    editOpen.value = false
    notify.success(t('admin.roles.saved'))
    await load()
    await auth.refresh() // own permissions may have changed
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

// --- delete ----------------------------------------------------------------------------------------------------------
const toDelete = ref<Role | null>(null)
const deleteOpen = computed({
  get: () => toDelete.value !== null,
  set: (open) => {
    if (!open) toDelete.value = null
  },
})

async function remove(): Promise<void> {
  if (!toDelete.value) return
  await api.delete(`/roles/${toDelete.value.id}`)
  notify.success(t('admin.roles.deleted'))
  await load()
}
</script>

<template>
  <page-header :title="t('admin.roles.title')" :subtitle="t('admin.roles.subtitle')">
    <template #actions>
      <v-btn color="primary" :prepend-icon="mdiPlus" @click="openEdit(null)">{{ t('admin.roles.create') }}</v-btn>
    </template>
  </page-header>

  <v-card>
    <v-data-table :headers="headers" :items="roles" :loading="loading" item-value="id" density="comfortable">
      <template #[`item.name`]="{ item }">
        <span class="font-weight-medium">{{ item.name }}</span>
        <v-chip v-if="item.builtin" size="x-small" class="ml-2">{{ t('admin.builtin') }}</v-chip>
      </template>
      <template #[`item.permissions`]="{ value }">
        <v-chip v-for="permission in value" :key="permission" size="small" class="mr-1 my-1">{{ t(`permissions.${permission.replace('.', '_')}`) }}</v-chip>
        <span v-if="!value.length" class="text-medium-emphasis">{{ t('common.none') }}</span>
      </template>
      <template #[`item.actions`]="{ item }">
        <v-btn :icon="mdiPencil" variant="text" size="small" :aria-label="t('admin.roles.edit')" @click="openEdit(item)" />
        <v-btn v-if="!item.builtin" :icon="mdiDelete" variant="text" color="error" size="small" :aria-label="t('common.delete')" @click="toDelete = item" />
      </template>
    </v-data-table>
  </v-card>

  <v-dialog v-model="editOpen" max-width="560">
    <v-card :title="editing ? t('admin.roles.edit') : t('admin.roles.create')">
      <v-form @submit.prevent="save">
        <v-card-text>
          <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
          <v-text-field
            v-model="name"
            :label="requiredLabel(t('admin.roles.name'))"
            :disabled="editing?.builtin"
            :hint="editing?.builtin ? t('admin.roles.builtinHint') : t('admin.roles.nameHint')"
            persistent-hint
            class="mb-2"
          />
          <v-text-field v-model="description" :label="t('admin.roles.description')" maxlength="500" class="mb-2" />
          <div class="text-subtitle-2 mb-1">{{ t('admin.roles.permissions') }}</div>
          <v-checkbox
            v-for="permission in GLOBAL_PERMISSIONS"
            :key="permission"
            v-model="permissions"
            :value="permission"
            :label="t(`permissions.${permission.replace('.', '_')}`)"
            density="compact"
            hide-details
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="editOpen = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="busy" :disabled="!name.trim()">{{ t('common.save') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>

  <confirm-dialog
    v-model="deleteOpen"
    :title="t('common.delete')"
    :text="t('admin.roles.deleteConfirm', { name: toDelete?.name ?? '' })"
    :confirm-label="t('common.delete')"
    :action="remove"
  />
</template>
