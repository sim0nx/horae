import { createI18n } from 'vue-i18n'

import en from './en'

export type MessageSchema = typeof en

export const i18n = createI18n<[MessageSchema], 'en'>({
  // Composition API mode; the option is deprecated but still defaults to true until vue-i18n v12.
  // eslint-disable-next-line @typescript-eslint/no-deprecated
  legacy: false,
  locale: 'en',
  fallbackLocale: 'en',
  messages: { en },
})
