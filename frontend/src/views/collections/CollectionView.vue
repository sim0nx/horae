<script setup lang="ts">
import { mdiDelete, mdiDownload, mdiUpload } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'

import { api, API_BASE, errorMessage } from '@/api/client'
import type { Collection, ImportResult } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import CopyField from '@/components/CopyField.vue'
import SharingCard from '@/components/SharingCard.vue'
import { colorOf } from '@/composables/calendar'
import { useFormat } from '@/composables/format'
import { requiredLabel } from '@/composables/required'
import { useInstanceStore } from '@/stores/instance'
import { useNotifyStore } from '@/stores/notify'
import FreeBusyCard from '@/views/collections/FreeBusyCard.vue'

/** One calendar or address book: settings, sharing, import and export. */
const props = defineProps<{ id: string }>()
/** Something the list beside it shows has changed. */
const emit = defineEmits<{ changed: [] }>()

const { t } = useI18n()
const router = useRouter()
const notify = useNotifyStore()
const instance = useInstanceStore()
const { number } = useFormat()

const collection = ref<Collection | null>(null)
const error = ref('')
const zones = ['UTC', ...Intl.supportedValuesOf('timeZone')]

const name = ref('')
const description = ref('')
const color = ref('')
const timezone = ref<string | null>(null)
const transparent = ref(false)

function show(value: Collection): void {
  collection.value = value
  name.value = value.display_name
  description.value = value.description
  color.value = colorOf(value)
  timezone.value = value.timezone
  transparent.value = value.transparent
}

async function load(): Promise<void> {
  error.value = ''
  collection.value = null
  try {
    const [value] = await Promise.all([api.get<Collection>(`/collections/${props.id}`), instance.load()])
    show(value)
  } catch (err) {
    error.value = errorMessage(err)
  }
}
watch(() => props.id, load, { immediate: true })

/** Of shared collections, name and colour can be changed for oneself; they are stored with the entry in the own home. */
const personal = computed(() => collection.value?.bound === true)
const editable = computed(() => collection.value?.can_manage === true || personal.value)
const davUrl = computed(() => {
  if (!collection.value || !instance.instance) return ''
  return new URL(collection.value.url, instance.instance.dav_url).href
})

const busy = ref(false)
async function save(): Promise<void> {
  const current = collection.value
  if (!current) return
  busy.value = true
  try {
    const body: Record<string, unknown> = { display_name: name.value.trim() }
    if (color.value !== colorOf(current)) body.color = color.value
    if (!personal.value) {
      body.description = description.value
      if (current.kind === 'calendar') Object.assign(body, { timezone: timezone.value ?? '', transparent: transparent.value })
    }
    show(await api.patch<Collection>(`/collections/${props.id}`, body))
    notify.success(t('collections.saved'))
    emit('changed')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    busy.value = false
  }
}

// --- import ----------------------------------------------------------------------------------------------------------
const fileInput = ref<HTMLInputElement | null>(null)
const importing = ref(false)
const result = ref<ImportResult | null>(null)

async function importFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = '' // the same file can be chosen again
  if (!file) return
  const limit = instance.instance?.max_import_mb ?? 0
  if (limit && file.size > limit * 1024 * 1024) {
    notify.error(t('collections.importTooLarge', { n: limit }))
    return
  }
  importing.value = true
  result.value = null
  try {
    result.value = await api.post<ImportResult>(`/collections/${props.id}/import`, file)
    show(await api.get<Collection>(`/collections/${props.id}`))
    emit('changed')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    importing.value = false
  }
}

const deleteOpen = ref(false)
async function remove(): Promise<void> {
  await api.delete(`/collections/${props.id}`)
  notify.success(t('collections.deleted'))
  emit('changed')
  await router.push({ name: 'collections' })
}
</script>

<template>
  <v-alert v-if="error" type="error" variant="tonal" :text="error" />
  <v-skeleton-loader v-else-if="!collection" type="card@2" />
  <template v-else>
    <div class="d-flex align-center ga-3 mb-4">
      <span class="side-item__color collection__mark" :style="{ background: colorOf(collection) }" />
      <div class="flex-grow-1 collection__head">
        <h2 class="collection__name">{{ collection.display_name }}</h2>
        <div class="text-medium-emphasis text-body-2">
          {{ t(`collections.kinds.${collection.kind}`) }} · {{ collection.is_owner ? t('collections.myself') : collection.owner.display_name }} ·
          {{ t(`collections.entries.${collection.kind}`, { n: number(collection.items) }, collection.items) }}
        </div>
      </div>
      <v-btn v-if="collection.can_delete" variant="text" color="error" :prepend-icon="mdiDelete" @click="deleteOpen = true">{{ t('common.delete') }}</v-btn>
    </div>

    <sharing-card
      v-if="collection.can_manage"
      :path="`/collections/${collection.id}`"
      :owner-id="collection.owner.id"
      :title="t('sharing.title')"
      :text="t('sharing.text')"
      :calendar="collection.kind === 'calendar'"
      class="mb-4"
    />

    <v-card :title="t('collections.settings')" class="mb-4">
      <v-form @submit.prevent="save">
        <v-card-text>
          <p v-if="personal" class="text-medium-emphasis mb-4">{{ t('collections.personal') }}</p>
          <div class="d-flex ga-3 align-start">
            <v-text-field v-model="name" :label="requiredLabel(t('collections.name'))" :disabled="!editable" maxlength="200" />
            <label class="collection__color" :title="t('collections.color')">
              <input v-model="color" type="color" :disabled="!editable" :aria-label="t('collections.color')" />
            </label>
          </div>
          <template v-if="!personal">
            <v-text-field v-model="description" :label="t('collections.description')" :disabled="!editable" maxlength="500" />
            <template v-if="collection.kind === 'calendar'">
              <v-autocomplete
                v-model="timezone"
                :items="zones"
                clearable
                :label="t('collections.timezone')"
                :hint="t('collections.timezoneHint')"
                persistent-hint
                :disabled="!editable"
                class="mb-2"
              />
              <v-switch v-model="transparent" :label="t('collections.transparent')" color="primary" hide-details :disabled="!editable" />
            </template>
          </template>
        </v-card-text>
        <v-card-actions v-if="editable"
          ><v-spacer /><v-btn type="submit" color="primary" :loading="busy" :disabled="!name.trim()">{{ t('common.save') }}</v-btn></v-card-actions
        >
      </v-form>
    </v-card>

    <free-busy-card v-if="collection.is_owner && collection.kind === 'calendar' && instance.instance?.public_free_busy" :id="collection.id" class="mb-4" />

    <v-card v-if="collection.access !== 'custom'" :title="t('collections.data')">
      <v-card-text>
        <copy-field :value="davUrl" :label="t('collections.url')" class="mb-4" />
        <template v-if="collection.access !== 'free-busy'">
          <p class="text-medium-emphasis mb-4">{{ t(`collections.importText.${collection.kind}`) }}</p>
          <div class="d-flex flex-wrap ga-2">
            <v-btn variant="tonal" :prepend-icon="mdiDownload" :href="`${API_BASE}/collections/${collection.id}/export`">{{ t('collections.export') }}</v-btn>
            <v-btn v-if="collection.can_write" variant="tonal" :prepend-icon="mdiUpload" :loading="importing" @click="fileInput?.click()">{{
              t('collections.import')
            }}</v-btn>
            <input
              ref="fileInput"
              type="file"
              hidden
              :accept="collection.kind === 'calendar' ? '.ics,text/calendar' : '.vcf,text/vcard'"
              @change="importFile"
            />
          </div>
        </template>
        <v-alert v-if="result" :type="result.failed ? 'warning' : 'success'" variant="tonal" class="mt-4">
          {{ t('collections.imported', { created: number(result.created), updated: number(result.updated), failed: number(result.failed) }) }}
          <ul v-if="result.problems.length" class="mt-2 pl-4">
            <li v-for="problem in result.problems" :key="problem.uid">
              <code>{{ problem.uid }}</code> {{ problem.message }}
            </li>
          </ul>
        </v-alert>
      </v-card-text>
    </v-card>

    <confirm-dialog
      v-model="deleteOpen"
      :title="t('common.delete')"
      :text="t(`collections.deleteText.${collection.kind}`, { name: collection.display_name, n: number(collection.items) })"
      :confirm-label="t('common.delete')"
      :typed="collection.items ? collection.display_name : undefined"
      :typed-label="t('collections.typeName', { name: collection.display_name })"
      :action="remove"
    />
  </template>
</template>

<style scoped>
.collection__head {
  min-width: 0;
}
.collection__name {
  font-size: 1.35rem;
  font-weight: 600;
  line-height: 1.25;
  letter-spacing: -0.02em;
  overflow-wrap: anywhere;
}
.collection__mark {
  width: 20px;
  height: 20px;
  border-radius: 6px;
}
.collection__color input {
  width: 48px;
  height: 48px;
  padding: 4px;
  border: 1px solid rgba(var(--v-border-color), 0.4);
  border-radius: 10px;
  background: transparent;
  cursor: pointer;
}
</style>
