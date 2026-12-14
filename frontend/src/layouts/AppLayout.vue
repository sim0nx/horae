<script setup lang="ts">
import {
  mdiAccountCircle,
  mdiAccountGroup,
  mdiAccountMultiple,
  mdiCalendar,
  mdiCalendarMultiple,
  mdiCardAccountDetails,
  mdiCellphoneLink,
  mdiClipboardTextClock,
  mdiCog,
  mdiDoor,
  mdiDoorClosed,
  mdiRobot,
  mdiChevronLeft,
  mdiChevronRight,
  mdiLogout,
  mdiMenu,
  mdiMonitor,
  mdiShareVariant,
  mdiShieldAccount,
  mdiViewDashboard,
  mdiWeatherNight,
  mdiWeatherSunny,
} from '@mdi/js'
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useDisplay } from 'vuetify'

import { api } from '@/api/client'
import type { GlobalPermission, RoomRequest } from '@/api/types'
import AppLogo from '@/components/AppLogo.vue'
import { colorOf } from '@/composables/calendar'
import { useAuthStore } from '@/stores/auth'
import { useCollectionsStore } from '@/stores/collections'
import { useThemeStore } from '@/stores/theme'

interface NavItem {
  title: string
  icon: string
  to: { name: string }
  permission?: GlobalPermission
  badge?: number
}

const { t } = useI18n()
const auth = useAuthStore()
const themeStore = useThemeStore()
const router = useRouter()
const route = useRoute()
const collections = useCollectionsStore()
// the sidebar stays from tablet width up; only phones get the slim top bar
const { smAndDown: mobile } = useDisplay()

const drawerOpen = ref(!mobile.value)

const waiting = ref(0)
async function countWaiting(): Promise<void> {
  try {
    waiting.value = (await api.get<RoomRequest[]>('/room-requests')).length
  } catch {
    waiting.value = 0 // the entry is only a shortcut
  }
}
onMounted(countWaiting)
// answering on the page changes the count
watch(
  () => route.name,
  (name, before) => {
    if (before === 'room-requests' || name === 'room-requests') void countWaiting()
  },
)
const rail = ref(false)

const mainItems = computed<NavItem[]>(() => [
  { title: t('nav.calendar'), icon: mdiCalendar, to: { name: 'home' } },
  { title: t('nav.contacts'), icon: mdiCardAccountDetails, to: { name: 'contacts' } },
  { title: t('nav.collections'), icon: mdiShareVariant, to: { name: 'collections' } },
  // requests to rooms wait for their managers: shown to resource managers, and to whoever has some waiting
  ...(auth.can('resource.manage') || waiting.value > 0
    ? [{ title: t('nav.roomRequests'), icon: mdiDoorClosed, to: { name: 'room-requests' }, badge: waiting.value }]
    : []),
])
const adminItems = computed<NavItem[]>(() =>
  (
    [
      { title: t('nav.overview'), icon: mdiViewDashboard, to: { name: 'overview' }, permission: 'admin' },
      { title: t('nav.users'), icon: mdiAccountMultiple, to: { name: 'users' }, permission: 'user.manage' },
      { title: t('nav.roles'), icon: mdiShieldAccount, to: { name: 'roles' }, permission: 'user.manage' },
      { title: t('nav.groups'), icon: mdiAccountGroup, to: { name: 'groups' }, permission: 'user.manage' },
      { title: t('nav.serviceAccounts'), icon: mdiRobot, to: { name: 'service-accounts' }, permission: 'user.manage' },
      { title: t('nav.resources'), icon: mdiDoor, to: { name: 'resources' }, permission: 'resource.manage' },
      { title: t('nav.allCollections'), icon: mdiCalendarMultiple, to: { name: 'all-collections' }, permission: 'collection.manage' },
      { title: t('nav.audit'), icon: mdiClipboardTextClock, to: { name: 'audit' }, permission: 'audit.read' },
      { title: t('nav.settings'), icon: mdiCog, to: { name: 'settings' }, permission: 'user.manage' },
    ] satisfies NavItem[]
  ).filter((item) => auth.can(item.permission)),
)

const themeIcon = computed(() => ({ system: mdiMonitor, light: mdiWeatherSunny, dark: mdiWeatherNight })[themeStore.preference])
const themeLabel = computed(() => t('theme.label', { mode: t(`theme.${themeStore.preference}`) }))

// initials for the avatar: "Dev Admin" -> "DA", else the first letter of the e-mail
const initials = computed(() => {
  const name = auth.me?.full_name.trim()
  if (name)
    return name
      .split(/\s+/)
      .slice(0, 2)
      .map((part) => part.charAt(0).toUpperCase())
      .join('')
  return (auth.me?.email.charAt(0) || '?').toUpperCase()
})

function toggleDrawer(): void {
  if (mobile.value) drawerOpen.value = !drawerOpen.value
  else rail.value = !rail.value
}

async function logout(): Promise<void> {
  await auth.logout()
  await router.push({ name: 'login' })
}
</script>

<template>
  <v-navigation-drawer v-model="drawerOpen" :rail="!mobile && rail" :temporary="mobile" :permanent="!mobile" color="sidebar" width="248" class="app-nav">
    <div class="app-nav__brand" :class="{ 'app-nav__brand--rail': rail && !mobile }">
      <app-logo :compact="rail && !mobile" />
    </div>

    <v-list nav density="compact" class="app-nav__list">
      <v-list-subheader v-if="!rail || mobile">{{ t('nav.main') }}</v-list-subheader>
      <v-list-item
        v-for="item in mainItems"
        :key="item.to.name"
        :to="item.to"
        :prepend-icon="item.icon"
        :title="item.title"
        :exact="item.to.name === 'home'"
        :active="item.to.name === 'collections' && route.name === 'collection' ? true : undefined"
        rounded="lg"
        color="primary"
      >
        <template v-if="item.badge" #append><v-badge :content="item.badge" color="primary" inline /></template>
      </v-list-item>
      <!-- the key to the colours of the calendar; a click hides or shows one -->
      <template v-if="route.name === 'home' && collections.calendars.length">
        <v-list-subheader v-if="!rail || mobile" class="mt-3">{{ t('nav.calendars') }}</v-list-subheader>
        <v-divider v-else class="my-2 mx-2" />
        <v-list-item
          v-for="item in collections.calendars"
          :key="item.id"
          role="checkbox"
          :aria-checked="!collections.hidden.includes(item.id)"
          :title="item.display_name"
          :subtitle="item.is_owner ? undefined : item.owner.display_name"
          rounded="lg"
          class="app-nav__calendar"
          :class="{ 'app-nav__calendar--off': collections.hidden.includes(item.id) }"
          @click="collections.toggle(item.id)"
        >
          <template #prepend><span class="app-nav__color" :style="{ '--color': colorOf(item) }" /></template>
        </v-list-item>
      </template>
      <template v-if="adminItems.length">
        <v-list-subheader v-if="!rail || mobile" class="mt-3">{{ t('nav.administration') }}</v-list-subheader>
        <v-divider v-else class="my-2 mx-2" />
        <v-list-item v-for="item in adminItems" :key="item.to.name" :to="item.to" :prepend-icon="item.icon" :title="item.title" rounded="lg" color="primary" />
      </template>
    </v-list>

    <template #append>
      <div class="app-nav__footer">
        <v-menu location="top start" offset="8">
          <template #activator="{ props }">
            <button v-bind="props" type="button" class="app-nav__user" :aria-label="t('nav.account')">
              <v-avatar size="32" color="primary" class="mono text-caption font-weight-bold">{{ initials }}</v-avatar>
              <span v-if="!rail || mobile" class="app-nav__user-text">
                <span class="app-nav__user-name">{{ auth.me?.full_name || auth.me?.email }}</span>
                <span class="app-nav__user-mail">{{ auth.me?.email }}</span>
              </span>
            </button>
          </template>
          <v-list density="compact" min-width="220">
            <v-list-item :prepend-icon="mdiAccountCircle" :title="t('nav.profile')" :to="{ name: 'profile' }" :active="false" />
            <v-list-item
              v-if="!auth.restriction"
              :prepend-icon="mdiCellphoneLink"
              :title="t('nav.setup')"
              :to="{ name: 'profile', query: { tab: 'devices' } }"
              :active="false"
            />
            <v-list-item :prepend-icon="themeIcon" :title="themeLabel" @click="themeStore.cycle()" />
            <v-divider class="my-1" />
            <v-list-item :prepend-icon="mdiLogout" :title="t('nav.logout')" @click="logout" />
          </v-list>
        </v-menu>
        <v-btn
          v-if="!mobile"
          :icon="rail ? mdiChevronRight : mdiChevronLeft"
          variant="text"
          size="small"
          class="app-nav__collapse"
          :aria-label="rail ? t('nav.expand') : t('nav.collapse')"
          :title="rail ? t('nav.expand') : t('nav.collapse')"
          @click="toggleDrawer"
        />
      </div>
    </template>
  </v-navigation-drawer>

  <!-- phones: a slim bar to open the navigation -->
  <v-app-bar v-if="mobile" color="sidebar" density="compact" flat>
    <v-app-bar-nav-icon :icon="mdiMenu" :aria-label="t('nav.menu')" @click="toggleDrawer" />
    <app-logo class="app-bar__logo" />
  </v-app-bar>

  <v-main>
    <v-container fluid class="app-main pa-4 pa-md-8">
      <v-alert v-if="auth.restriction" type="warning" variant="tonal" class="mb-6" :text="t(`restriction.${auth.restriction}`)" />
      <router-view />
    </v-container>
  </v-main>
</template>

<style scoped>
.app-nav {
  border-right: 1px solid rgba(150, 180, 225, 0.16) !important;
}
.v-theme--dark.app-nav:not(.v-navigation-drawer--temporary) {
  background: rgba(9, 15, 32, 0.45) !important;
}
.app-nav__brand {
  color: #fff;
  padding: 20px 16px 12px;
}
.app-nav__brand--rail {
  padding: 20px 13px 12px;
}
.app-nav__list :deep(.v-list-subheader) {
  font-size: 0.75rem;
  font-weight: 500;
  color: #9db0cb;
  min-height: 28px;
}
.app-nav__list :deep(.v-list-item) {
  color: #c3d0e4;
  margin-bottom: 2px;
}
.app-nav__list :deep(.v-list-item--active) {
  background: linear-gradient(90deg, rgba(45, 212, 191, 0.3), rgba(45, 212, 191, 0.08));
  color: #7df3e3;
}
.app-nav__list :deep(.v-list-item--active > .v-list-item__overlay) {
  opacity: 0;
}
.app-nav__color {
  width: 12px;
  height: 12px;
  margin: 0 38px 0 6px;
  border: 2px solid var(--color);
  border-radius: 4px;
  background: var(--color);
}
.app-nav__calendar--off .app-nav__color {
  background: transparent;
}
.app-nav__calendar--off :deep(.v-list-item-title) {
  opacity: 0.65;
}
.app-nav__list :deep(.v-list-item-title) {
  font-size: 0.875rem;
  font-weight: 500;
}
.app-nav__footer {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 10px 8px 14px;
  border-top: 1px solid rgba(150, 180, 225, 0.12);
}
.app-nav__user {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: 1;
  min-width: 0;
  padding: 6px;
  border-radius: 10px;
  border: 0;
  background: transparent;
  color: #e2e8f0;
  text-align: left;
  cursor: pointer;
}
.app-nav__user:hover,
.app-nav__user:focus-visible {
  background: rgba(150, 180, 225, 0.1);
  outline: none;
}
.app-nav__user-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.app-nav__user-name,
.app-nav__user-mail {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.app-nav__user-name {
  font-size: 0.84rem;
  font-weight: 500;
}
.app-nav__user-mail {
  font-size: 0.72rem;
  color: #9db0cb;
}
.app-nav__collapse {
  color: #9db0cb;
}
.app-main {
  max-width: 1560px;
}
</style>
