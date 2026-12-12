<script setup lang="ts">
import { mdiDelete } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import { ACCESS_LEVELS, type AccessLevel, type DavPrincipal, type Grant, type GranteeKind } from '@/api/types'
import PrincipalPicker from '@/components/PrincipalPicker.vue'
import { useNotifyStore } from '@/stores/notify'

/** Who may access a collection, or everything a principal owns; `path` is the API path of either. */
const props = defineProps<{ path: string; title: string; text: string; ownerId: string; calendar?: boolean }>()

const { t } = useI18n()
const notify = useNotifyStore()

const grants = ref<Grant[]>([])
const kind = ref<GranteeKind>('principal')
const grantee = ref<DavPrincipal | null>(null)
const level = ref<AccessLevel>('read')
const busy = ref(false)

const kinds = computed(() => (['principal', 'authenticated'] as const).map((value) => ({ value, title: t(`sharing.grantees.${value}`) })))

const levels = computed(() =>
  ACCESS_LEVELS.filter((value) => props.calendar || value !== 'free-busy').map((value) => ({ value, title: t(`sharing.levels.${value}`) })),
)

/** The grant that lets everybody with an account send invitations; it shows nothing of the calendars. */
const onlyInvites = (grant: Grant): boolean => grant.privileges.length === 1 && grant.privileges[0] === 'schedule-deliver'

async function load(): Promise<void> {
  try {
    grants.value = await api.get<Grant[]>(`${props.path}/grants`)
  } catch (err) {
    notify.error(errorMessage(err))
  }
}
watch(() => props.path, load, { immediate: true })

const complete = computed(() => kind.value !== 'principal' || grantee.value !== null)

async function put(granteeKind: GranteeKind, granteeId: string | null, value: AccessLevel): Promise<void> {
  busy.value = true
  try {
    await api.put(`${props.path}/grants`, { grantee_kind: granteeKind, grantee_id: granteeId, level: value })
    notify.success(t('sharing.saved'))
    grantee.value = null
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    busy.value = false
    await load()
  }
}

async function remove(grant: Grant): Promise<void> {
  try {
    await api.delete(`${props.path}/grants/${grant.id}`)
    notify.success(t('sharing.removed'))
  } catch (err) {
    notify.error(errorMessage(err))
  }
  await load()
}
</script>

<template>
  <v-card :title="title">
    <v-card-text>
      <p class="text-medium-emphasis mb-4">{{ text }}</p>
      <v-table v-if="grants.length" density="comfortable" class="mb-4">
        <tbody>
          <tr v-for="grant in grants" :key="grant.id">
            <td>
              {{ grant.grantee?.display_name ?? t(`sharing.grantees.${grant.grantee_kind}`) }}
              <span v-if="grant.grantee?.email" class="text-medium-emphasis text-caption ml-1">{{ grant.grantee.email }}</span>
            </td>
            <td style="width: 260px">
              <span v-if="grant.inherited" class="text-medium-emphasis">{{ t(`sharing.levels.${grant.level}`) }} · {{ t('sharing.inherited') }}</span>
              <span v-else-if="onlyInvites(grant)" class="text-medium-emphasis">{{ t('sharing.invitesOnly') }}</span>
              <v-select
                v-else
                :model-value="grant.level"
                :items="grant.level === 'custom' ? [{ value: 'custom', title: grant.privileges.join(', ') }, ...levels] : levels"
                :aria-label="t('sharing.level')"
                density="compact"
                variant="plain"
                hide-details
                :disabled="busy"
                @update:model-value="(value) => value !== 'custom' && put(grant.grantee_kind, grant.grantee?.id ?? null, value)"
              />
            </td>
            <td class="text-end" style="width: 56px">
              <v-btn
                v-if="!grant.inherited && !onlyInvites(grant)"
                :icon="mdiDelete"
                variant="text"
                color="error"
                size="small"
                :aria-label="t('common.remove')"
                @click="remove(grant)"
              />
            </td>
          </tr>
        </tbody>
      </v-table>
      <p v-else class="mb-4">{{ t('sharing.none') }}</p>

      <v-form class="d-flex flex-wrap ga-2 align-start" @submit.prevent="put(kind, kind === 'principal' ? (grantee?.id ?? null) : null, level)">
        <v-select v-model="kind" :items="kinds" :label="t('sharing.with')" density="compact" hide-details style="min-width: 190px; max-width: 240px" />
        <div v-if="kind === 'principal'" class="flex-grow-1" style="min-width: 220px">
          <principal-picker v-model="grantee" :label="t('sharing.person')" :exclude="[ownerId]" density="compact" hide-details />
        </div>
        <v-select v-model="level" :items="levels" :label="t('sharing.level')" density="compact" hide-details style="min-width: 190px; max-width: 240px" />
        <v-btn type="submit" color="primary" height="40" :loading="busy" :disabled="!complete">{{ t('sharing.add') }}</v-btn>
      </v-form>
    </v-card-text>
  </v-card>
</template>
