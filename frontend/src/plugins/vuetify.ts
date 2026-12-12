import 'vuetify/styles'

import { createVuetify } from 'vuetify'
import { aliases, mdi } from 'vuetify/iconsets/mdi-svg'

// per-request CSP nonce from the backend; in the Vite dev server the placeholder stays and no CSP applies
const cspNonce = document.querySelector<HTMLMetaElement>('meta[name="csp-nonce"]')?.content

// "Dark console" design: graphite/navy surfaces, teal accent; the light variant keeps the same accent.
// The theme names stay `light`/`dark`, so the "system" preference still resolves through Vuetify.
export default createVuetify({
  // SVG icons from @mdi/js: no icon webfont, nothing loaded from third parties
  icons: { defaultSet: 'mdi', aliases, sets: { mdi } },
  theme: {
    cspNonce,
    defaultTheme: 'dark',
    themes: {
      dark: {
        dark: true,
        colors: {
          background: '#0B1120',
          surface: '#111827',
          'surface-bright': '#1E293B',
          'surface-light': '#1E293B',
          'surface-variant': '#1E293B',
          'on-surface-variant': '#CBD5E1',
          'on-background': '#E2E8F0',
          'on-surface': '#E2E8F0',
          sidebar: '#0F172A',
          'on-sidebar': '#CBD5E1',
          primary: '#2DD4BF',
          'on-primary': '#042F2E',
          secondary: '#38BDF8',
          success: '#34D399',
          info: '#38BDF8',
          warning: '#FBBF24',
          error: '#F87171',
        },
        variables: {
          'border-color': '#94A3B8',
          'border-opacity': 0.16,
          'high-emphasis-opacity': 0.92,
          'medium-emphasis-opacity': 0.62,
          'hover-opacity': 0.06,
        },
      },
      light: {
        dark: false,
        colors: {
          background: '#F1F5F9',
          surface: '#FFFFFF',
          'surface-bright': '#FFFFFF',
          'surface-light': '#F1F5F9',
          'surface-variant': '#E2E8F0',
          'on-surface-variant': '#334155',
          'on-background': '#0F172A',
          'on-surface': '#0F172A',
          sidebar: '#0F172A',
          'on-sidebar': '#CBD5E1',
          primary: '#0D9488',
          'on-primary': '#FFFFFF',
          secondary: '#0284C7',
          success: '#059669',
          info: '#0284C7',
          warning: '#D97706',
          error: '#DC2626',
        },
        variables: {
          'border-color': '#0F172A',
          'border-opacity': 0.1,
          'medium-emphasis-opacity': 0.64,
        },
      },
    },
  },
  defaults: {
    VCard: { flat: true, border: true, rounded: 'lg' },
    VSheet: { rounded: 'lg' },
    VBtn: { variant: 'flat', rounded: 'lg' },
    VTextField: { variant: 'outlined', density: 'comfortable', rounded: 'lg' },
    VTextarea: { variant: 'outlined', density: 'comfortable', rounded: 'lg' },
    VSelect: { variant: 'outlined', density: 'comfortable', rounded: 'lg' },
    VAutocomplete: { variant: 'outlined', density: 'comfortable', rounded: 'lg' },
    VCombobox: { variant: 'outlined', density: 'comfortable', rounded: 'lg' },
    VAlert: { rounded: 'lg' },
    VChip: { rounded: 'md' },
    VDataTable: { density: 'comfortable', hover: true },
    VDataTableServer: { density: 'comfortable', hover: true },
    VTabs: { color: 'primary', density: 'comfortable' },
    VDialog: { scrollable: true },
    VSnackbar: { rounded: 'lg', location: 'bottom right' },
  },
})
