<script setup lang="ts">
import { mdiArrowLeft, mdiBookAccount, mdiCalendar, mdiCog, mdiPlus } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useDisplay } from 'vuetify'
import { useRoute, useRouter } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import type { Collection, MyPrincipal } from '@/api/types'
import CreateCollectionDialog from '@/components/CreateCollectionDialog.vue'
import PageHeader from '@/components/PageHeader.vue'
import SharingCard from '@/components/SharingCard.vue'
import { colorOf } from '@/composables/calendar'
import { useFormat } from '@/composables/format'
import { useCollectionsStore } from '@/stores/collections'
import { useNotifyStore } from '@/stores/notify'
import CollectionView from '@/views/collections/CollectionView.vue'

/**
 * Own calendars and address books and those of groups and other people on the left, the chosen one on the right. Phones show
 * one of the two. Administrators also get here for collections that are not in their list.
 */
const props = defineProps<{ id?: string }>()
const { t } = useI18n()
const { mdAndUp: wide } = useDisplay()
const route = useRoute()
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

/** What applies to all calendars: where invitations go, and sharing everything. */
const general = computed(() => !props.id && route.query.view === 'general')
const current = computed(() => props.id ?? (wide.value && !general.value ? sections.value[0]?.rows[0]?.id : undefined))
const list = computed(() => wide.value || (!current.value && !general.value))
const shared = computed(() => store.collections.find((item) => item.id === current.value && !item.is_owner))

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
const owners = computed(() =>
  me.value ? [{ id: me.value.id, title: t('collections.myself') }, ...me.value.groups.map((group) => ({ id: group.id, title: group.display_name }))] : [],
)

async function created(collection: Collection): Promise<void> {
  await store.load()
  await router.push({ name: 'collection', params: { id: collection.id } })
}
</script>

<template>
  <page-header v-if="list" :title="t('collections.title')" :subtitle="t('collections.subtitle')">
    <template #actions
      ><v-btn color="primary" :prepend-icon="mdiPlus" @click="createOpen = true">{{ t('collections.create') }}</v-btn></template
    >
  </page-header>

  <div class="collections">
    <v-card v-if="list" class="pa-2">
      <template v-for="section in sections" :key="section.key">
        <div class="collections__label">{{ t(`collections.${section.key}`) }}</div>
        <router-link
          v-for="item in section.rows"
          :key="item.id"
          :to="{ name: 'collection', params: { id: item.id } }"
          class="side-item"
          :class="{ 'side-item--active': item.id === current }"
          :aria-current="item.id === current ? 'page' : undefined"
        >
          <v-icon :icon="item.kind === 'calendar' ? mdiCalendar : mdiBookAccount" :color="colorOf(item)" :aria-label="t(`collections.kinds.${item.kind}`)" />
          <span class="side-item__text">
            <span class="side-item__title">{{ item.display_name }}</span>
            <span class="side-item__note">{{
              item.is_owner
                ? t(`collections.entries.${item.kind}`, { n: number(item.items) }, item.items)
                : `${item.owner.display_name} · ${t(`sharing.levels.${item.access}`)}`
            }}</span>
          </span>
          <v-chip v-if="item.is_owner && item.is_default" size="x-small">{{ t('collections.default') }}</v-chip>
        </router-link>
      </template>
      <v-divider class="my-2" />
      <router-link
        :to="{ name: 'collections', query: { view: 'general' } }"
        class="side-item"
        :class="{ 'side-item--active': general }"
        :aria-current="general ? 'page' : undefined"
      >
        <v-icon :icon="mdiCog" />
        <span class="side-item__text">
          <span class="side-item__title">{{ t('collections.general') }}</span>
          <span class="side-item__note">{{ t('collections.generalHint') }}</span>
        </span>
      </router-link>
    </v-card>

    <div v-if="current || general" class="collections__detail">
      <v-btn v-if="!wide" variant="text" :prepend-icon="mdiArrowLeft" :to="{ name: 'collections' }" class="mb-3">{{ t('collections.back') }}</v-btn>
      <template v-if="current">
        <collection-view :id="current" :key="current" @changed="store.load()" />
        <v-card v-if="shared" class="mt-4 px-4 py-1">
          <v-switch
            :model-value="shared.bound"
            :label="t('collections.onDevices')"
            color="primary"
            hide-details
            @update:model-value="(value) => shared && bind(shared, value)"
          />
        </v-card>
      </template>
      <template v-else-if="me">
        <v-card :title="t('collections.invitations')" class="mb-4">
          <v-card-text>
            <p class="text-medium-emphasis mb-4">{{ t('collections.invitationsText') }}</p>
            <v-select
              :model-value="me.default_calendar_id"
              :items="store.calendars.filter((item) => item.is_owner && item.components.includes('VEVENT'))"
              item-title="display_name"
              item-value="id"
              :label="t('collections.invitationsCalendar')"
              hide-details
              style="max-width: 420px"
              @update:model-value="(id) => id && makeDefault(id)"
            />
          </v-card-text>
        </v-card>
        <sharing-card :path="`/principals/${me.id}`" :owner-id="me.id" :title="t('sharing.everything')" :text="t('sharing.everythingText')" calendar />
      </template>
    </div>
  </div>

  <create-collection-dialog v-model="createOpen" :owners="owners" @created="created" />
</template>

<style scoped>
.collections {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-items: start;
  gap: 24px;
}
.collections__detail {
  min-width: 0;
}
.collections__label {
  padding: 10px 12px 6px;
  font-size: 0.8rem;
  opacity: var(--v-medium-emphasis-opacity);
}
@media (min-width: 960px) {
  .collections {
    grid-template-columns: minmax(230px, 300px) minmax(0, 1fr);
  }
}
</style>
