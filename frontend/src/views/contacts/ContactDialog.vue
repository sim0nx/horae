<script setup lang="ts">
import { mdiClose, mdiDelete, mdiPlus } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useDisplay } from 'vuetify'

import { api, errorMessage } from '@/api/client'
import type { Collection, Contact, PostalAddress } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import DateField from '@/components/DateField.vue'
import { useNotifyStore } from '@/stores/notify'
import TypedList from '@/views/contacts/TypedList.vue'

/** Show, create and change a contact; fields of the card that are not shown here stay as they are. */
const props = defineProps<{ contactId: string | null; books: Collection[] }>()
const open = defineModel<boolean>({ required: true })
const emit = defineEmits<{ changed: [] }>()

const { t } = useI18n()
const notify = useNotifyStore()
const { xs } = useDisplay()

type Fields = Omit<Contact, 'item_id' | 'collection_id' | 'etag' | 'can_edit' | 'photo' | 'updated_at'>
const TEXTS = ['given_name', 'family_name', 'full_name', 'nickname', 'organization', 'title'] as const
const ADDRESS = ['street', 'postal_code', 'city', 'region', 'country'] as const satisfies (keyof PostalAddress)[]

const empty = (): Fields => ({
  full_name: '',
  given_name: '',
  family_name: '',
  nickname: '',
  organization: '',
  title: '',
  emails: [{ value: '', type: 'work' }],
  phones: [{ value: '', type: 'cell' }],
  addresses: [],
  urls: [],
  birthday: '',
  note: '',
  categories: [],
})
const emptyAddress = (): PostalAddress => ({ type: 'home', street: '', city: '', region: '', postal_code: '', country: '' })

const contact = ref<Contact | null>(null)
const form = ref<Fields>(empty())
const bookId = ref('')
const loading = ref(false)
const busy = ref(false)
const error = ref('')

async function load(): Promise<void> {
  contact.value = null
  form.value = empty()
  error.value = ''
  bookId.value = props.books.find((book) => book.is_owner)?.id ?? props.books[0]?.id ?? ''
  if (!props.contactId) return
  loading.value = true
  try {
    const shown = await api.get<Contact>(`/contacts/${props.contactId}`)
    contact.value = shown
    const names = Object.keys(empty()) as (keyof Fields)[]
    form.value = Object.fromEntries(names.map((name) => [name, shown[name]])) as Fields
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}
watch(open, (isOpen) => {
  if (isOpen) void load()
})

const editable = computed(() => (props.contactId ? contact.value?.can_edit === true : true))
const named = computed(() => [form.value.full_name, form.value.given_name, form.value.family_name, form.value.organization].some((value) => value.trim()))
const heading = computed(() => contact.value?.full_name ?? (props.contactId ? '' : t('contacts.create')))

async function save(): Promise<void> {
  busy.value = true
  error.value = ''
  const filled = <T extends { value: string }>(rows: T[]): T[] => rows.filter((row) => row.value.trim())
  const body = {
    ...form.value,
    emails: filled(form.value.emails),
    phones: filled(form.value.phones),
    urls: filled(form.value.urls),
    addresses: form.value.addresses.filter((row) => ADDRESS.some((name) => row[name].trim())),
  }
  // the display name follows the other names unless somebody chose a different one
  const before = contact.value
  if (before && before.full_name === `${before.given_name} ${before.family_name}`.trim() && body.full_name === before.full_name) body.full_name = ''
  try {
    if (before) await api.put(`/contacts/${before.item_id}`, { ...body, etag: before.etag })
    else await api.post('/contacts', { ...body, collection_id: bookId.value })
    notify.success(t('contacts.saved'))
    open.value = false
    emit('changed')
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

const deleteOpen = ref(false)
async function remove(): Promise<void> {
  if (!contact.value) return
  await api.delete(`/contacts/${contact.value.item_id}`)
  notify.success(t('contacts.deleted'))
  open.value = false
  emit('changed')
}
</script>

<template>
  <v-dialog v-model="open" max-width="680" :fullscreen="xs">
    <v-card>
      <v-card-title class="d-flex align-center ga-3 pt-4">
        <v-avatar v-if="contact?.photo" :image="contact.photo" size="44" />
        <span class="flex-grow-1 text-truncate">{{ heading }}</span>
        <v-btn :icon="mdiClose" variant="text" size="small" :aria-label="t('common.close')" @click="open = false" />
      </v-card-title>
      <v-card-text>
        <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
        <v-skeleton-loader v-if="loading" type="article" />
        <v-form v-else id="contact-form" :readonly="!editable" class="pt-1" @submit.prevent="save">
          <v-select
            v-if="!contactId && books.length > 1"
            v-model="bookId"
            :items="books"
            item-title="display_name"
            item-value="id"
            :label="t('contacts.book')"
          />
          <div class="contact-form__names">
            <v-text-field v-for="name in TEXTS" :key="name" v-model="form[name]" :label="t(`contacts.fields.${name}`)" maxlength="500" density="compact" />
          </div>
          <typed-list v-model="form.emails" :label="t('contacts.fields.email')" :types="['work', 'home']" />
          <typed-list v-model="form.phones" :label="t('contacts.fields.phone')" :types="['cell', 'work', 'home', 'fax']" input-type="tel" />
          <div v-for="(address, index) in form.addresses" :key="index" class="d-flex ga-2 align-start mb-2">
            <div class="contact-form__names flex-grow-1">
              <v-text-field
                v-for="name in ADDRESS"
                :key="name"
                v-model="address[name]"
                :label="t(`contacts.address.${name}`)"
                maxlength="500"
                density="compact"
                hide-details
                class="mb-2"
              />
            </div>
            <v-btn :icon="mdiClose" variant="text" size="small" :aria-label="t('common.remove')" @click="form.addresses.splice(index, 1)" />
          </div>
          <v-btn variant="text" size="small" :prepend-icon="mdiPlus" class="mb-3" @click="form.addresses.push(emptyAddress())">{{
            t('contacts.fields.address')
          }}</v-btn>
          <typed-list v-model="form.urls" :label="t('contacts.fields.url')" :types="['home', 'work']" />
          <date-field v-model="form.birthday" :label="t('contacts.fields.birthday')" optional />
          <v-combobox
            v-model="form.categories"
            multiple
            chips
            closable-chips
            :label="t('contacts.fields.categories')"
            :hint="t('common.enterEach')"
            persistent-hint
            class="mb-3"
          />
          <v-textarea v-model="form.note" :label="t('contacts.fields.note')" rows="2" auto-grow maxlength="20000" hide-details />
        </v-form>
      </v-card-text>
      <v-card-actions>
        <v-btn v-if="contact?.can_edit" :prepend-icon="mdiDelete" variant="text" color="error" @click="deleteOpen = true">{{ t('common.delete') }}</v-btn>
        <v-spacer />
        <v-btn variant="text" @click="open = false">{{ t(editable ? 'common.cancel' : 'common.close') }}</v-btn>
        <v-btn v-if="editable" type="submit" form="contact-form" color="primary" :loading="busy" :disabled="!named || loading">{{ t('common.save') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
  <confirm-dialog
    v-model="deleteOpen"
    :title="t('common.delete')"
    :text="t('contacts.deleteText', { name: contact?.full_name ?? '' })"
    :confirm-label="t('common.delete')"
    :action="remove"
  />
</template>

<style scoped>
.contact-form__names {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 0 8px;
}
</style>
