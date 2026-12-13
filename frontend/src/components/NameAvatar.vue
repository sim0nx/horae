<script setup lang="ts">
import { computed } from 'vue'

import { colorOf } from '@/composables/calendar'
import { initialsOf } from '@/composables/format'

/** A person or group as a coloured circle with initials, or their picture. The colour follows from the name. */
const props = withDefaults(defineProps<{ name: string; image?: string | null; size?: number }>(), { image: null, size: 34 })

const initials = computed(() => initialsOf(props.name))
const color = computed(() => colorOf({ id: props.name, color: null }))
</script>

<template>
  <v-avatar v-if="image" :image="image" :size="size" />
  <span v-else class="name-avatar" :style="{ '--color': color, width: `${size}px`, height: `${size}px`, fontSize: `${size * 0.36}px` }" aria-hidden="true">{{
    initials
  }}</span>
</template>

<style scoped>
.name-avatar {
  display: inline-grid;
  flex: none;
  place-items: center;
  border-radius: 50%;
  background: color-mix(in srgb, var(--color) 46%, rgb(var(--v-theme-surface)));
  color: rgb(var(--v-theme-on-surface));
  font-weight: 600;
  letter-spacing: 0.02em;
}
</style>
