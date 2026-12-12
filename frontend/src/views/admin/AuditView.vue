<script setup lang="ts">
import { mdiCheckCircle, mdiCloseCircle } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { AuditEvent, AuditPage } from '@/api/types'
import { useFormat } from '@/composables/format'
import { useNotifyStore } from '@/stores/notify'
import PageHeader from '@/components/PageHeader.vue'

const { t } = useI18n()
const notify = useNotifyStore()
const { dateTime } = useFormat()

const action = ref('')
const actor = ref('')
const target = ref('')
const result = ref<'any' | 'ok' | 'failed'>('any')
const since = ref('')
const until = ref('')
const page = ref(1)
const itemsPerPage = ref(50)

const events = ref<AuditEvent[]>([])
const total = ref(0)
const loading = ref(false)
const selected = ref<AuditEvent | null>(null)

const headers = computed(() => [
  { title: t('admin.audit.columns.at'), key: 'at', sortable: false },
  { title: t('admin.audit.columns.actor'), key: 'actor_label', sortable: false },
  { title: t('admin.audit.columns.action'), key: 'action', sortable: false },
  { title: t('admin.audit.columns.target'), key: 'target_label', sortable: false },
  { title: t('admin.audit.columns.ip'), key: 'ip', sortable: false },
  { title: t('admin.audit.columns.result'), key: 'success', sortable: false, align: 'center' as const },
])

const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/

function validDay(value: string): boolean {
  return ISO_DAY.test(value) && !Number.isNaN(new Date(`${value}T00:00:00`).getTime())
}

function isoDayRule(value: string): true | string {
  return !value || validDay(value) || t('common.isoDate')
}

/** `YYYY-MM-DD` → ISO timestamp at the start (or end) of that local day; incomplete input is ignored. */
function dayBound(value: string, end: boolean): string | null {
  if (!validDay(value)) return null
  const day = new Date(`${value}T00:00:00`)
  if (end) day.setDate(day.getDate() + 1)
  return day.toISOString()
}

let debounce: ReturnType<typeof setTimeout> | undefined
let controller: AbortController | null = null

async function load(): Promise<void> {
  controller?.abort()
  controller = new AbortController()
  loading.value = true
  try {
    const response = await api.get<AuditPage>('/audit', {
      query: {
        action: action.value.trim() || null,
        actor: actor.value.trim() || null,
        target: target.value.trim() || null,
        success: result.value === 'any' ? null : result.value === 'ok',
        since: dayBound(since.value, false),
        until: dayBound(until.value, true),
        offset: (page.value - 1) * itemsPerPage.value,
        limit: itemsPerPage.value,
      },
      signal: controller.signal,
    })
    events.value = response.items
    total.value = response.total
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') return
    notify.error(errorMessage(err))
  } finally {
    loading.value = false
  }
}

watch([page, itemsPerPage], load, { immediate: true })
watch([action, actor, target, result, since, until], () => {
  clearTimeout(debounce)
  debounce = setTimeout(() => {
    page.value = 1
    void load()
  }, 300)
})

const detailRows = computed(() => {
  const event = selected.value
  if (!event) return []
  return [
    [t('admin.audit.columns.at'), dateTime(event.at)],
    [t('admin.audit.columns.action'), event.action],
    [t('admin.audit.columns.result'), event.success ? t('admin.audit.ok') : t('admin.audit.failed')],
    [t('admin.audit.columns.actor'), event.actor_label ?? '—'],
    [t('admin.audit.fields.actorType'), event.actor_type],
    [t('admin.audit.fields.via'), event.via ?? '—'],
    [t('admin.audit.columns.target'), event.target_label ?? '—'],
    [t('admin.audit.fields.targetType'), event.target_type ?? '—'],
    [t('admin.audit.fields.targetId'), event.target_id ?? '—'],
    [t('admin.audit.columns.ip'), event.ip ?? '—'],
    [t('admin.audit.fields.userAgent'), event.user_agent ?? '—'],
  ]
})
</script>

<template>
  <page-header :title="t('admin.audit.title')" :subtitle="t('admin.audit.subtitle')" />

  <v-card>
    <v-card-text>
      <v-row dense>
        <v-col cols="12" sm="6" md="4"><v-text-field v-model="action" :label="t('admin.audit.action')" density="compact" clearable hide-details /></v-col>
        <v-col cols="12" sm="6" md="4"><v-text-field v-model="actor" :label="t('admin.audit.actor')" density="compact" clearable hide-details /></v-col>
        <v-col cols="12" sm="6" md="4"><v-text-field v-model="target" :label="t('admin.audit.target')" density="compact" clearable hide-details /></v-col>
        <v-col cols="12" sm="6" md="4">
          <v-select
            v-model="result"
            :label="t('admin.audit.result')"
            :items="[
              { value: 'any', title: t('admin.audit.any') },
              { value: 'ok', title: t('admin.audit.ok') },
              { value: 'failed', title: t('admin.audit.failed') },
            ]"
            density="compact"
            hide-details
          />
        </v-col>
        <!-- plain text in ISO form: native date inputs follow the browser locale (e.g. MM/DD/YYYY) -->
        <v-col cols="6" md="4">
          <v-text-field v-model="since" :label="t('admin.audit.since')" placeholder="YYYY-MM-DD" :rules="[isoDayRule]" maxlength="10" density="compact" />
        </v-col>
        <v-col cols="6" md="4">
          <v-text-field v-model="until" :label="t('admin.audit.until')" placeholder="YYYY-MM-DD" :rules="[isoDayRule]" maxlength="10" density="compact" />
        </v-col>
      </v-row>
    </v-card-text>
    <v-data-table-server
      v-model:page="page"
      v-model:items-per-page="itemsPerPage"
      :headers="headers"
      :items="events"
      :items-length="total"
      :loading="loading"
      :items-per-page-options="[25, 50, 100, 250]"
      :no-data-text="t('admin.audit.none')"
      item-value="id"
      density="compact"
      hover
      @click:row="(_event: unknown, { item }: { item: AuditEvent }) => (selected = item)"
    >
      <template #[`item.at`]="{ value }"
        ><span class="text-no-wrap">{{ dateTime(value) }}</span></template
      >
      <template #[`item.actor_label`]="{ value }">{{ value ?? '—' }}</template>
      <template #[`item.action`]="{ value }"
        ><code class="text-caption">{{ value }}</code></template
      >
      <template #[`item.target_label`]="{ value }">{{ value ?? '—' }}</template>
      <template #[`item.ip`]="{ value }">{{ value ?? '—' }}</template>
      <template #[`item.success`]="{ value }">
        <v-icon
          :icon="value ? mdiCheckCircle : mdiCloseCircle"
          :color="value ? 'success' : 'error'"
          size="small"
          :aria-label="value ? t('admin.audit.ok') : t('admin.audit.failed')"
        />
      </template>
    </v-data-table-server>
  </v-card>

  <v-navigation-drawer :model-value="selected !== null" location="right" temporary width="440" @update:model-value="(open) => !open && (selected = null)">
    <template v-if="selected">
      <v-toolbar density="compact" :title="t('admin.audit.details', { id: selected.id })">
        <v-btn variant="text" @click="selected = null">{{ t('common.close') }}</v-btn>
      </v-toolbar>
      <v-table density="compact">
        <tbody>
          <tr v-for="[label, value] in detailRows" :key="label">
            <th class="text-no-wrap align-top">{{ label }}</th>
            <td class="wrap">{{ value }}</td>
          </tr>
        </tbody>
      </v-table>
      <div class="pa-4">
        <div class="text-subtitle-2 mb-1">{{ t('admin.audit.fields.details') }}</div>
        <v-sheet border rounded class="pa-2 font-monospace text-caption json">{{ JSON.stringify(selected.details, null, 2) }}</v-sheet>
      </div>
    </template>
  </v-navigation-drawer>
</template>

<style scoped>
.wrap {
  word-break: break-word;
}
.json {
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
