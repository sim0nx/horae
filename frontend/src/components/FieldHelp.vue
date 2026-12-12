<script setup lang="ts">
import { mdiInformationOutline } from '@mdi/js'

/** Info icon for a form field: hover or focus shows the detailed explanation. */
defineProps<{ text: string }>()
</script>

<template>
  <v-tooltip location="top" max-width="380" open-on-focus>
    <template #activator="{ props: activator }">
      <v-icon v-bind="activator" :icon="mdiInformationOutline" size="small" class="field-help" tabindex="0" :aria-label="text" />
    </template>
    <span class="field-help-text">{{ text }}</span>
  </v-tooltip>
</template>

<style scoped>
.field-help {
  cursor: help;
  opacity: 0.7;
}

.field-help-text {
  white-space: pre-line;
}
</style>
