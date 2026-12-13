<script setup lang="ts">
import { mdiAccountPlus, mdiArrowLeft, mdiCardAccountDetails, mdiMagnify } from '@mdi/js'
import { computed, onMounted, onScopeDispose, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useDisplay } from 'vuetify'

import { api, errorMessage } from '@/api/client'
import type { Contact, ContactPage } from '@/api/types'
import CollectionSelect from '@/components/CollectionSelect.vue'
import EmptyState from '@/components/EmptyState.vue'
import NameAvatar from '@/components/NameAvatar.vue'
import PageHeader from '@/components/PageHeader.vue'
import { useCollectionsStore } from '@/stores/collections'
import { useNotifyStore } from '@/stores/notify'
import ContactCard from '@/views/contacts/ContactCard.vue'
import ContactDialog from '@/views/contacts/ContactDialog.vue'

/** The people of the address books; with enough room the chosen one is shown beside the list. */
const PAGE = 50
const { t } = useI18n()
const notify = useNotifyStore()
const store = useCollectionsStore()
const { mdAndUp: wide } = useDisplay()

const query = ref('')
const book = ref<string | null>(null)
const page = ref(1)
const result = ref<ContactPage | null>(null)
let latest = 0

async function load(): Promise<void> {
  const request = ++latest
  try {
    const found = await api.get<ContactPage>('/contacts', {
      query: { q: query.value.trim(), collection: book.value, offset: (page.value - 1) * PAGE, limit: PAGE },
    })
    if (request === latest) result.value = found
  } catch (err) {
    notify.error(errorMessage(err))
  }
}
let timer: ReturnType<typeof setTimeout> | undefined
watch([query, book], () => {
  clearTimeout(timer)
  timer = setTimeout(() => {
    if (page.value === 1) void load()
    else page.value = 1
  }, 200)
})
watch(page, load)
onScopeDispose(() => {
  clearTimeout(timer)
})
onMounted(async () => {
  await Promise.all([
    load(),
    store.load().catch((err: unknown) => {
      notify.error(errorMessage(err))
    }),
  ])
})

const pages = computed(() => Math.ceil((result.value?.total ?? 0) / PAGE))
const bookNames = computed(() =>
  Object.fromEntries(store.addressBooks.map((item) => [item.id, item.is_owner ? item.display_name : `${item.display_name} · ${item.owner.display_name}`])),
)
const writable = computed(() => store.addressBooks.filter((item) => item.can_write))

const chosen = ref<string | null>(null)
/** The chosen contact; beside the list the first one, if none was chosen. */
const current = computed(() => {
  const items = result.value?.items ?? []
  return items.find((item) => item.item_id === chosen.value) ?? (wide.value ? items[0] : undefined) ?? null
})
/** Phones show either the list or the person. */
const list = computed(() => wide.value || !current.value)

const dialogOpen = ref(false)
const edited = ref<string | null>(null)
function edit(contact: Contact | null): void {
  edited.value = contact?.item_id ?? null
  dialogOpen.value = true
}
const card = ref<{ load: () => Promise<void> } | null>(null)
async function changed(): Promise<void> {
  await Promise.all([load(), card.value?.load()])
}
</script>

<template>
  <page-header v-if="list" :title="t('contacts.title')" :subtitle="t('contacts.subtitle')">
    <template #actions
      ><v-btn color="primary" :prepend-icon="mdiAccountPlus" :disabled="!writable.length" @click="edit(null)">{{ t('contacts.create') }}</v-btn></template
    >
  </page-header>
  <div v-if="list" class="d-flex flex-wrap ga-2 mb-4">
    <v-text-field
      v-model="query"
      :prepend-inner-icon="mdiMagnify"
      :label="t('contacts.search')"
      clearable
      hide-details
      style="min-width: 220px"
      @click:clear="query = ''"
    />
    <collection-select
      v-if="store.addressBooks.length > 1"
      v-model="book"
      :items="store.addressBooks"
      :all-label="t('contacts.allBooks')"
      :label="t('contacts.book')"
      hide-details
      style="min-width: 220px; max-width: 320px"
    />
  </div>
  <v-card v-if="result && !result.items.length">
    <empty-state :icon="mdiCardAccountDetails" :title="t(query ? 'contacts.noMatch' : 'contacts.none')" />
  </v-card>
  <div v-else-if="result" class="contacts">
    <div v-if="list">
      <v-card class="pa-2">
        <button
          v-for="contact in result.items"
          :key="contact.item_id"
          type="button"
          class="side-item"
          :class="{ 'side-item--active': contact.item_id === current?.item_id }"
          :aria-current="contact.item_id === current?.item_id || undefined"
          @click="chosen = contact.item_id"
        >
          <name-avatar :name="contact.full_name" />
          <span class="side-item__text">
            <span class="side-item__title">{{ contact.full_name }}</span>
            <span class="side-item__note">{{
              [contact.organization || contact.emails[0]?.value, store.addressBooks.length > 1 ? bookNames[contact.collection_id] : '']
                .filter(Boolean)
                .join(' · ')
            }}</span>
          </span>
        </button>
      </v-card>
      <v-pagination v-if="pages > 1" v-model="page" :length="pages" :total-visible="3" density="comfortable" class="mt-4" />
    </div>
    <div v-if="current">
      <v-btn v-if="!wide" variant="text" :prepend-icon="mdiArrowLeft" class="mb-3" @click="chosen = null">{{ t('contacts.back') }}</v-btn>
      <contact-card ref="card" :contact-id="current.item_id" :book="bookNames[current.collection_id] ?? ''" @edit="edit(current)" />
    </div>
  </div>
  <contact-dialog v-model="dialogOpen" :contact-id="edited" :books="writable" @changed="changed" />
</template>

<style scoped>
.contacts {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-items: start;
  gap: 20px;
}
@media (min-width: 960px) {
  .contacts {
    grid-template-columns: minmax(240px, 2fr) minmax(0, 3fr);
  }
}
</style>
