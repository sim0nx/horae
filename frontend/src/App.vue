<script setup lang="ts">
import { watchEffect } from 'vue'
import { useTheme } from 'vuetify'

import AppSnackbar from '@/components/AppSnackbar.vue'
import ConfirmationDialog from '@/components/ConfirmationDialog.vue'
import { useThemeStore } from '@/stores/theme'

const theme = useTheme()
const themeStore = useThemeStore()

watchEffect(() => {
  void theme.change(themeStore.preference)
})
</script>

<template>
  <v-app>
    <router-view />
    <app-snackbar />
    <confirmation-dialog />
  </v-app>
</template>
