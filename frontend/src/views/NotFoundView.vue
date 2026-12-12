<script setup lang="ts">
import { useI18n } from 'vue-i18n'

const { t } = useI18n()
</script>

<template>
  <v-empty-state :headline="t('notFound.title')" text="404">
    <template #actions>
      <v-btn color="primary" :to="{ name: 'home' }">{{ t('notFound.home') }}</v-btn>
    </template>
  </v-empty-state>
</template>
