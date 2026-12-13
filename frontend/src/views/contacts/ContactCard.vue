<script setup lang="ts">
import { mdiCake, mdiCalendarPlus, mdiEmail, mdiMapMarker, mdiPencil, mdiPhone, mdiText, mdiWeb } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import type { Contact, DavPrincipal, PostalAddress } from '@/api/types'
import NameAvatar from '@/components/NameAvatar.vue'
import { safeLink } from '@/composables/links'

/** A person from an address book, to read; changing is done in the dialog. */
const props = defineProps<{ contactId: string; book: string }>()
const emit = defineEmits<{ edit: [] }>()

const { t } = useI18n()
const router = useRouter()

const contact = ref<Contact | null>(null)
/** The account behind one of the addresses: only people with an account here receive invitations. */
const account = ref<DavPrincipal | null>(null)
const error = ref('')
let latest = 0

async function load(): Promise<void> {
  const request = ++latest
  error.value = ''
  try {
    const shown = await api.get<Contact>(`/contacts/${props.contactId}`)
    if (request !== latest) return
    contact.value = shown
    account.value = null
    for (const { value } of shown.emails) {
      const email = value.toLowerCase()
      const found = (await api.get<DavPrincipal[]>('/principals', { query: { q: email, kind: ['individual'] } })).find((item) => item.email === email)
      if (request !== latest) return
      if (found) {
        account.value = found
        break
      }
    }
  } catch (err) {
    if (request === latest) error.value = errorMessage(err)
  }
}
watch(() => props.contactId, load, { immediate: true })
defineExpose({ load })

const typeOf = (type: string): string => (['work', 'home', 'cell', 'fax'].includes(type) ? t(`contacts.types.${type}`) : type)
const oneLine = (address: PostalAddress): string =>
  [address.street, [address.postal_code, address.city].filter(Boolean).join(' '), address.region, address.country].filter(Boolean).join(', ')

// only fixed schemes in front of what is stored: cards come from anywhere
const rows = computed(() => {
  const shown = contact.value
  if (!shown) return []
  return [
    ...shown.emails.map((item) => ({ icon: mdiEmail, text: item.value, note: typeOf(item.type), href: `mailto:${encodeURIComponent(item.value)}` })),
    ...shown.phones.map((item) => ({ icon: mdiPhone, text: item.value, note: typeOf(item.type), href: `tel:${item.value.replace(/[^\d+]/g, '')}` })),
    ...shown.addresses.map((item) => ({ icon: mdiMapMarker, text: oneLine(item), note: typeOf(item.type), href: null })),
    ...shown.urls.map((item) => ({ icon: mdiWeb, text: item.value, note: typeOf(item.type), href: safeLink(item.value) })),
    ...(shown.birthday ? [{ icon: mdiCake, text: shown.birthday, note: t('contacts.fields.birthday'), href: null }] : []),
    ...(shown.note ? [{ icon: mdiText, text: shown.note, note: t('contacts.fields.note'), href: null }] : []),
  ].filter((row) => row.text.trim())
})

function invite(): void {
  const person = account.value
  // in the history entry, not in the address: names and addresses do not belong into logs
  if (person?.email) void router.push({ name: 'home', state: { inviteEmail: person.email, inviteName: person.display_name } })
}
</script>

<template>
  <v-card class="pa-6">
    <v-alert v-if="error" type="error" variant="tonal" :text="error" />
    <v-skeleton-loader v-else-if="!contact" type="list-item-avatar-two-line, paragraph" />
    <template v-else>
      <div class="d-flex align-center ga-4 mb-5">
        <name-avatar :name="contact.full_name" :image="contact.photo" :size="64" />
        <div class="contact-card__head">
          <h2 class="contact-card__name">{{ contact.full_name }}</h2>
          <div class="text-medium-emphasis">{{ [contact.title, contact.organization].filter(Boolean).join(', ') || book }}</div>
        </div>
      </div>
      <div v-for="(row, index) in rows" :key="index" class="contact-card__row">
        <v-icon :icon="row.icon" size="18" class="mt-1" />
        <a v-if="row.href" :href="row.href" :target="row.href.startsWith('http') ? '_blank' : undefined" rel="noopener noreferrer" class="contact-card__text">{{
          row.text
        }}</a>
        <span v-else class="contact-card__text">{{ row.text }}</span>
        <span class="text-medium-emphasis text-body-2">{{ row.note }}</span>
      </div>
      <div v-if="contact.categories.length" class="d-flex flex-wrap ga-1 mt-4">
        <v-chip v-for="name in contact.categories" :key="name" size="small">{{ name }}</v-chip>
      </div>
      <div class="d-flex flex-wrap ga-2 mt-6">
        <v-btn variant="outlined" :prepend-icon="mdiPencil" @click="emit('edit')">{{ t(contact.can_edit ? 'common.edit' : 'common.details') }}</v-btn>
        <v-btn v-if="account" color="primary" :prepend-icon="mdiCalendarPlus" @click="invite">{{ t('contacts.invite') }}</v-btn>
      </div>
    </template>
  </v-card>
</template>

<style scoped>
.contact-card__head {
  min-width: 0;
}
.contact-card__name {
  font-size: 1.35rem;
  font-weight: 600;
  line-height: 1.25;
  letter-spacing: -0.02em;
  overflow-wrap: anywhere;
}
.contact-card__row {
  display: flex;
  gap: 14px;
  padding: 11px 0;
  border-top: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
}
.contact-card__text {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
  white-space: pre-line;
}
</style>
