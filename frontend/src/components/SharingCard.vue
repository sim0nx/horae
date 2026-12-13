<script setup lang="ts">
import { mdiAccountGroup, mdiClose, mdiLock } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import { ACCESS_LEVELS, type AccessLevel, type DavPrincipal, type Grant, type GranteeKind } from '@/api/types'
import NameAvatar from '@/components/NameAvatar.vue'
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
      <v-form class="d-flex flex-wrap ga-2 align-start mb-4" @submit.prevent="put(kind, kind === 'principal' ? (grantee?.id ?? null) : null, level)">
        <v-select v-model="kind" :items="kinds" :label="t('sharing.with')" density="compact" hide-details style="min-width: 190px; max-width: 240px" />
        <div v-if="kind === 'principal'" class="flex-grow-1" style="min-width: 220px">
          <principal-picker v-model="grantee" :label="t('sharing.person')" :exclude="[ownerId]" density="compact" hide-details />
        </div>
        <v-select v-model="level" :items="levels" :label="t('sharing.level')" density="compact" hide-details style="min-width: 190px; max-width: 240px" />
        <v-btn type="submit" color="primary" height="40" :loading="busy" :disabled="!complete">{{ t('sharing.add') }}</v-btn>
      </v-form>

      <div v-for="grant in grants" :key="grant.id" class="sharing__row">
        <name-avatar v-if="grant.grantee" :name="grant.grantee.display_name" />
        <span v-else class="sharing__all"><v-icon :icon="mdiAccountGroup" size="18" /></span>
        <div class="sharing__who">
          <div class="font-weight-medium">{{ grant.grantee?.display_name ?? t(`sharing.grantees.${grant.grantee_kind}`) }}</div>
          <div v-if="grant.grantee" class="text-medium-emphasis text-body-2">{{ grant.grantee.email ?? t(`principals.kinds.${grant.grantee.kind}`) }}</div>
        </div>
        <span v-if="grant.inherited" class="text-medium-emphasis text-body-2">{{ t(`sharing.levels.${grant.level}`) }} · {{ t('sharing.inherited') }}</span>
        <span v-else-if="onlyInvites(grant)" class="text-medium-emphasis text-body-2">{{ t('sharing.invitesOnly') }}</span>
        <template v-else>
          <v-select
            :model-value="grant.level"
            :items="grant.level === 'custom' ? [{ value: 'custom', title: grant.privileges.join(', ') }, ...levels] : levels"
            :aria-label="t('sharing.level')"
            density="compact"
            hide-details
            class="sharing__level"
            :disabled="busy"
            @update:model-value="(value) => value !== 'custom' && put(grant.grantee_kind, grant.grantee?.id ?? null, value)"
          />
          <v-btn :icon="mdiClose" variant="text" size="small" :aria-label="t('common.remove')" :title="t('common.remove')" @click="remove(grant)" />
        </template>
      </div>
      <p v-if="!grants.length">{{ t('sharing.none') }}</p>
      <p v-if="calendar" class="sharing__note"><v-icon :icon="mdiLock" size="16" />{{ t('sharing.private') }}</p>
    </v-card-text>
  </v-card>
</template>

<style scoped>
.sharing__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  padding: 10px 0;
  border-top: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
}
.sharing__who {
  flex: 1 1 160px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.sharing__all {
  display: grid;
  flex: none;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  background: rgba(var(--v-theme-on-surface), 0.12);
}
.sharing__level {
  flex: 0 1 190px;
}
.sharing__note {
  display: flex;
  align-items: center;
  gap: 10px;
  padding-top: 14px;
  border-top: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  font-size: 0.84rem;
  opacity: var(--v-medium-emphasis-opacity);
}
</style>
