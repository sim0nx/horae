<script setup lang="ts">
/** A key figure: icon chip, label, monospace value and an optional caption. */
defineProps<{ label: string; value: string; icon?: string; hint?: string }>()
</script>

<template>
  <v-card class="h-100">
    <v-card-text class="pa-4">
      <div class="d-flex align-center ga-3 mb-3">
        <div v-if="icon" class="stat-tile__icon"><v-icon :icon="icon" size="18" /></div>
        <div class="text-body-2 text-medium-emphasis">{{ label }}</div>
      </div>
      <div class="mono stat-tile__value">{{ value }}</div>
      <div v-if="hint" class="text-caption text-medium-emphasis mt-1">{{ hint }}</div>
    </v-card-text>
  </v-card>
</template>

<style scoped>
.stat-tile__icon {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  display: grid;
  place-items: center;
  color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.12);
}
.stat-tile__value {
  font-size: 1.65rem;
  font-weight: 600;
  line-height: 1.1;
  letter-spacing: -0.02em;
}
</style>
