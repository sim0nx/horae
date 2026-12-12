<script setup lang="ts">
/** An invitation instead of an empty table: icon, headline, one line of explanation and an optional action slot. */
defineProps<{ icon: string; title: string; text?: string; dense?: boolean }>()
</script>

<template>
  <div class="empty-state" :class="{ 'empty-state--dense': dense }">
    <div class="empty-state__icon"><v-icon :icon="icon" :size="dense ? 22 : 28" /></div>
    <div class="text-subtitle-1 font-weight-medium">{{ title }}</div>
    <p v-if="text" class="text-body-2 text-medium-emphasis empty-state__text">{{ text }}</p>
    <div v-if="$slots.default" class="mt-4"><slot /></div>
  </div>
</template>

<style scoped>
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 40px 16px;
}
.empty-state--dense {
  padding: 20px 12px;
}
.empty-state__icon {
  width: 56px;
  height: 56px;
  border-radius: 16px;
  display: grid;
  place-items: center;
  margin-bottom: 14px;
  color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.1);
  border: 1px solid rgba(var(--v-theme-primary), 0.25);
}
.empty-state--dense .empty-state__icon {
  width: 44px;
  height: 44px;
  border-radius: 12px;
}
.empty-state__text {
  max-width: 420px;
  margin-top: 4px;
}
</style>
