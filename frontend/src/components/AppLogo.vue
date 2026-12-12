<script setup lang="ts">
import { mdiCalendarClock } from '@mdi/js'

/** Brand mark: a teal tile with a calendar glyph, optionally with the monospace wordmark. */
defineProps<{ compact?: boolean }>()
</script>

<template>
  <div class="d-flex align-center ga-3 app-logo">
    <div class="app-logo__mark" aria-hidden="true">
      <v-icon :icon="mdiCalendarClock" size="20" />
    </div>
    <div v-if="!compact" class="app-logo__text">
      <div class="mono app-logo__name">horae</div>
      <div class="app-logo__sub">calendars & contacts</div>
    </div>
  </div>
</template>

<style scoped>
.app-logo__mark {
  width: 34px;
  height: 34px;
  border-radius: 9px;
  display: grid;
  place-items: center;
  flex: none;
  background: rgb(var(--v-theme-primary));
  color: rgb(var(--v-theme-on-primary));
}
.app-logo__name {
  font-size: 0.95rem;
  font-weight: 600;
  line-height: 1.1;
  color: #f1f5f9;
}
.app-logo__sub {
  font-size: 0.7rem;
  letter-spacing: 0.02em;
  color: #94a3b8;
}
</style>
