<script setup lang="ts">
import { mdiBookAccount, mdiCalendar } from '@mdi/js'
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { Collection, CollectionKind } from '@/api/types'
import { requiredLabel } from '@/composables/required'

/** Creates a calendar or address book for one of several owners; the choice is only shown if there is one. */
const props = defineProps<{ owners: { id: string; title: string }[] }>()
const open = defineModel<boolean>({ required: true })
const emit = defineEmits<{ created: [collection: Collection] }>()

const { t } = useI18n()
const kind = ref<CollectionKind>('calendar')
const name = ref('')
const ownerId = ref('')
const busy = ref(false)
const error = ref('')

watch(open, (value) => {
  if (!value) return
  kind.value = 'calendar'
  name.value = ''
  ownerId.value = props.owners[0]?.id ?? ''
  error.value = ''
})

async function create(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    const timezone = kind.value === 'calendar' ? Intl.DateTimeFormat().resolvedOptions().timeZone : null
    const created = await api.post<Collection>('/collections', { kind: kind.value, display_name: name.value.trim(), owner_id: ownerId.value, timezone })
    open.value = false
    emit('created', created)
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <v-dialog v-model="open" max-width="520">
    <v-card :title="t('collections.createTitle')" :subtitle="owners.length === 1 ? owners[0]?.title : undefined">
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
          <v-btn variant="text" @click="open = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="busy" :disabled="!name.trim()">{{ t('common.create') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>
</template>
