<script setup lang="ts">
/** Page title with an optional subtitle and an actions slot on the right. */
defineProps<{ title: string; subtitle?: string }>()
</script>

<template>
  <div class="page-header d-flex flex-wrap align-center ga-3">
    <div class="page-header__text">
      <slot name="before" />
      <h1 class="page-header__title d-flex align-center ga-3 flex-wrap">
        {{ title }}
        <slot name="title-append" />
      </h1>
      <p v-if="subtitle" class="text-body-2 text-medium-emphasis mt-1">{{ subtitle }}</p>
    </div>
    <div v-if="$slots.actions" class="d-flex flex-wrap align-center ga-2"><slot name="actions" /></div>
  </div>
</template>

<style scoped>
/* long subtitles wrap in here, so that the actions stay beside them */
.page-header__text {
  flex: 1 1 280px;
  min-width: 0;
}
.page-header {
  margin-bottom: 28px;
}
.page-header__title {
  font-size: 1.6rem;
  font-weight: 600;
  letter-spacing: -0.02em;
  line-height: 1.2;
}
</style>
