<script setup lang="ts">
import { mdiAccountPlus, mdiCardAccountDetails, mdiMagnify } from '@mdi/js'
import { computed, onMounted, onScopeDispose, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { Contact, ContactPage } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import PageHeader from '@/components/PageHeader.vue'
import { useCollectionsStore } from '@/stores/collections'
import { useNotifyStore } from '@/stores/notify'
import ContactDialog from '@/views/contacts/ContactDialog.vue'

const PAGE = 50
const { t } = useI18n()
const notify = useNotifyStore()
const store = useCollectionsStore()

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
const bookNames = computed(() => Object.fromEntries(store.addressBooks.map((item) => [item.id, item.display_name])))
const writable = computed(() => store.addressBooks.filter((item) => item.can_write))

const dialogOpen = ref(false)
const selected = ref<string | null>(null)
function show(contact: Contact | null): void {
  selected.value = contact?.item_id ?? null
  dialogOpen.value = true
}
</script>

<template>
  <page-header :title="t('contacts.title')" :subtitle="t('contacts.subtitle')">
    <template #actions
      ><v-btn color="primary" :prepend-icon="mdiAccountPlus" :disabled="!writable.length" @click="show(null)">{{ t('contacts.create') }}</v-btn></template
    >
  </page-header>
  <div class="d-flex flex-wrap ga-2 mb-4">
    <v-text-field
      v-model="query"
      :prepend-inner-icon="mdiMagnify"
      :label="t('contacts.search')"
      clearable
      hide-details
      style="min-width: 220px"
      @click:clear="query = ''"
    />
    <v-select
      v-if="store.addressBooks.length > 1"
      v-model="book"
      :items="[{ id: null, display_name: t('contacts.allBooks') }, ...store.addressBooks]"
      item-title="display_name"
      item-value="id"
      :label="t('contacts.book')"
      hide-details
      style="max-width: 280px"
    />
  </div>
  <v-card>
    <empty-state v-if="result && !result.items.length" :icon="mdiCardAccountDetails" :title="t(query ? 'contacts.noMatch' : 'contacts.none')" />
    <v-table v-else hover>
      <thead>
        <tr>
          <th>{{ t('contacts.fields.full_name') }}</th>
          <th>{{ t('contacts.fields.email') }}</th>
          <th>{{ t('contacts.fields.phone') }}</th>
          <th>{{ t('contacts.fields.organization') }}</th>
          <th v-if="store.addressBooks.length > 1">{{ t('contacts.book') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="contact in result?.items" :key="contact.item_id" class="contacts__row" @click="show(contact)">
          <td>
            <button type="button" class="contacts__name" @click.stop="show(contact)">{{ contact.full_name }}</button>
          </td>
          <td>{{ contact.emails[0]?.value }}</td>
          <td class="mono">{{ contact.phones[0]?.value }}</td>
          <td>{{ contact.organization }}</td>
          <td v-if="store.addressBooks.length > 1" class="text-medium-emphasis">{{ bookNames[contact.collection_id] }}</td>
        </tr>
      </tbody>
    </v-table>
  </v-card>
  <v-pagination v-if="pages > 1" v-model="page" :length="pages" :total-visible="7" density="comfortable" class="mt-4" />
  <contact-dialog v-model="dialogOpen" :contact-id="selected" :books="writable" @changed="load" />
</template>

<style scoped>
.contacts__row {
  cursor: pointer;
}
.contacts__name {
  font-weight: 500;
  text-align: left;
}
</style>
