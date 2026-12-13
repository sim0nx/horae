<script setup lang="ts">
import { arc } from '@/composables/dial'

/** Brand mark: a part of the day on the 24-hour dial, optionally with the name. */
defineProps<{ compact?: boolean }>()
</script>

<template>
  <div class="d-flex align-center ga-3 app-logo">
    <svg viewBox="8 8 134 134" width="30" height="30" class="app-logo__mark" aria-hidden="true">
      <circle cx="75" cy="75" r="52" class="app-logo__track" />
      <path :d="arc({ from: 0, to: 8.4 }, 52)" class="app-logo__arc" />
      <circle cx="75" cy="23" r="13" class="app-logo__now" />
    </svg>
    <div v-if="!compact" class="app-logo__name">horae</div>
  </div>
</template>

<style scoped>
.app-logo__mark {
  flex: none;
  overflow: visible;
}
.app-logo__track,
.app-logo__arc {
  fill: none;
  stroke-width: 22;
  stroke-linecap: round;
}
.app-logo__track {
  stroke: #2f4a80;
}
.app-logo__arc {
  stroke: #2dd4bf;
}
.app-logo__now {
  fill: #fbbf24;
}
.app-logo__name {
  font-size: 1.15rem;
  font-weight: 600;
  letter-spacing: -0.02em;
  line-height: 1.1;
}
</style>
