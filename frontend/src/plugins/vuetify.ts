import 'vuetify/styles'

import { createVuetify } from 'vuetify'
import { aliases, mdi } from 'vuetify/iconsets/mdi-svg'

// per-request CSP nonce from the backend; in the Vite dev server the placeholder stays and no CSP applies
const cspNonce = document.querySelector<HTMLMetaElement>('meta[name="csp-nonce"]')?.content

// Navy surfaces with a little coloured light behind them, teal for what can be used or is chosen, amber only for "now".
// The surfaces themselves (gradients, the light) are in styles/console.css; the light theme has the same structure.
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
          background: '#0A1122',
          surface: '#111B30',
          'surface-bright': '#1A2845',
          'surface-light': '#1A2845',
          'surface-variant': '#1F3052',
          'on-surface-variant': '#D3DDEC',
          'on-background': '#EAF0FA',
          'on-surface': '#EAF0FA',
          sidebar: '#0C1428',
          'on-sidebar': '#C3D0E4',
          primary: '#2DD4BF',
          'on-primary': '#04282F',
          secondary: '#3B9DFC',
          success: '#34D399',
          info: '#38BDF8',
          warning: '#FBBF24',
          error: '#F87171',
          // "now" in the calendar, and nothing else
          now: '#FBBF24',
          'on-now': '#2A1C02',
          dial: '#1B2C50',
          'dial-band': '#2F4A80',
        },
        variables: {
          'border-color': '#96B4E1',
          'border-opacity': 0.16,
          'high-emphasis-opacity': 0.95,
          'medium-emphasis-opacity': 0.68,
          'hover-opacity': 0.06,
        },
      },
      light: {
        dark: false,
        colors: {
          background: '#EEF3FA',
          surface: '#FFFFFF',
          'surface-bright': '#FFFFFF',
          'surface-light': '#F1F5FB',
          'surface-variant': '#E0E8F3',
          'on-surface-variant': '#2C3A55',
          'on-background': '#0F1A30',
          'on-surface': '#0F1A30',
          sidebar: '#0C1428',
          'on-sidebar': '#C3D0E4',
          primary: '#0F766E',
          'on-primary': '#FFFFFF',
          secondary: '#0369A1',
          success: '#047857',
          info: '#0369A1',
          warning: '#B45309',
          error: '#DC2626',
          now: '#B45309',
          'on-now': '#FFFFFF',
          dial: '#DCE5F2',
          'dial-band': '#BFCFE6',
        },
        variables: {
          'border-color': '#1B2F55',
          'border-opacity': 0.13,
          'medium-emphasis-opacity': 0.7,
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
