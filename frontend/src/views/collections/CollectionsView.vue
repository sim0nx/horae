<script setup lang="ts">
import { mdiBookAccount, mdiCalendar, mdiPlus } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useDisplay } from 'vuetify'
import { useRouter } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import type { Collection, CollectionKind, MyPrincipal } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import SharingCard from '@/components/SharingCard.vue'
import { colorOf } from '@/composables/calendar'
import { useFormat } from '@/composables/format'
import { requiredLabel } from '@/composables/required'
import { useCollectionsStore } from '@/stores/collections'
import { useNotifyStore } from '@/stores/notify'

/** Own calendars and address books, and those of groups and other people the user has access to. */
const { t } = useI18n()
const { smAndUp } = useDisplay()
const router = useRouter()
const notify = useNotifyStore()
const store = useCollectionsStore()
const { number } = useFormat()

const me = ref<MyPrincipal | null>(null)

async function load(): Promise<void> {
  try {
    const [principal] = await Promise.all([api.get<MyPrincipal>('/principals/me'), store.load()])
    me.value = principal
  } catch (err) {
    notify.error(errorMessage(err))
  }
}
onMounted(load)

const sections = computed(() =>
  [
    { key: 'own', rows: store.collections.filter((item) => item.is_owner) },
    { key: 'shared', rows: store.collections.filter((item) => !item.is_owner) },
  ].filter((section) => section.key === 'own' || section.rows.length),
)

async function bind(collection: Collection, bound: boolean | null): Promise<void> {
  try {
    if (bound) await api.put(`/collections/${collection.id}/binding`)
    else await api.delete(`/collections/${collection.id}/binding`)
    await store.load()
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

async function makeDefault(id: string): Promise<void> {
  try {
    me.value = await api.patch<MyPrincipal>('/principals/me', { default_calendar_id: id })
    notify.success(t('collections.saved'))
    await store.load()
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

// --- create ----------------------------------------------------------------------------------------------------------
const createOpen = ref(false)
const kind = ref<CollectionKind>('calendar')
const name = ref('')
const ownerId = ref('')
const busy = ref(false)
const error = ref('')
const owners = computed(() =>
  me.value ? [{ id: me.value.id, title: t('collections.myself') }, ...me.value.groups.map((group) => ({ id: group.id, title: group.display_name }))] : [],
)

function openCreate(): void {
  kind.value = 'calendar'
  name.value = ''
  ownerId.value = me.value?.id ?? ''
  error.value = ''
  createOpen.value = true
}

async function create(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    const timezone = kind.value === 'calendar' ? Intl.DateTimeFormat().resolvedOptions().timeZone : null
    const created = await api.post<Collection>('/collections', { kind: kind.value, display_name: name.value.trim(), owner_id: ownerId.value, timezone })
    createOpen.value = false
    await router.push({ name: 'collection', params: { id: created.id } })
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <page-header :title="t('collections.title')" :subtitle="t('collections.subtitle')">
    <template #actions
      ><v-btn color="primary" :prepend-icon="mdiPlus" @click="openCreate">{{ t('collections.create') }}</v-btn></template
    >
  </page-header>

  <v-card v-for="section in sections" :key="section.key" :title="t(`collections.${section.key}`)" class="mb-4">
    <v-table>
      <tbody>
        <tr v-for="item in section.rows" :key="item.id">
          <td style="width: 44px">
            <v-icon :icon="item.kind === 'calendar' ? mdiCalendar : mdiBookAccount" :color="colorOf(item)" :aria-label="t(`collections.kinds.${item.kind}`)" />
          </td>
          <td>
            <router-link :to="{ name: 'collection', params: { id: item.id } }">{{ item.display_name }}</router-link>
            <span v-if="!item.is_owner" class="text-medium-emphasis ml-2">{{ item.owner.display_name }}</span>
            <v-chip v-if="item.is_owner && item.is_default" size="x-small" class="ml-2">{{ t('collections.default') }}</v-chip>
          </td>
          <td class="text-medium-emphasis">{{ t(`collections.entries.${item.kind}`, { n: number(item.items) }, item.items) }}</td>
          <td>{{ item.is_owner ? '' : t(`sharing.levels.${item.access}`) }}</td>
          <td class="text-end">
            <v-switch
              v-if="!item.is_owner"
              :model-value="item.bound"
              :label="smAndUp ? t('collections.onDevices') : undefined"
              :aria-label="t('collections.onDevices')"
              :title="t('collections.onDevices')"
              color="primary"
              density="compact"
              hide-details
              class="d-inline-flex text-no-wrap"
              @update:model-value="(value) => bind(item, value)"
            />
          </td>
        </tr>
      </tbody>
    </v-table>
  </v-card>

  <template v-if="me">
    <v-card :title="t('collections.invitations')" class="mb-4">
      <v-card-text>
        <p class="text-medium-emphasis mb-4">{{ t('collections.invitationsText') }}</p>
        <v-select
          :model-value="me.default_calendar_id"
          :items="store.calendars.filter((item) => item.is_owner && item.components.includes('VEVENT'))"
          item-title="display_name"
          item-value="id"
          :label="t('collections.invitationsCalendar')"
          style="max-width: 420px"
          @update:model-value="(id) => id && makeDefault(id)"
        />
      </v-card-text>
    </v-card>
    <sharing-card :path="`/principals/${me.id}`" :owner-id="me.id" :title="t('sharing.everything')" :text="t('sharing.everythingText')" calendar />
  </template>

  <v-dialog v-model="createOpen" max-width="520">
    <v-card :title="t('collections.create')">
      <v-form @submit.prevent="create">
        <v-card-text>
          <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
          <v-btn-toggle v-model="kind" mandatory density="comfortable" variant="outlined" divided color="primary" class="mb-5">
            <v-btn value="calendar" :prepend-icon="mdiCalendar">{{ t('collections.kinds.calendar') }}</v-btn>
            <v-btn value="addressbook" :prepend-icon="mdiBookAccount">{{ t('collections.kinds.addressbook') }}</v-btn>
          </v-btn-toggle>
          <v-text-field v-model="name" :label="requiredLabel(t('collections.name'))" maxlength="200" autofocus />
          <v-select v-if="owners.length > 1" v-model="ownerId" :items="owners" item-value="id" :label="t('collections.owner')" />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="createOpen = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="busy" :disabled="!name.trim()">{{ t('common.create') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>
</template>
