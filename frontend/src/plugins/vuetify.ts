import 'vuetify/styles'

import { createVuetify } from 'vuetify'
import { aliases, mdi } from 'vuetify/iconsets/mdi-svg'

// per-request CSP nonce from the backend; in the Vite dev server the placeholder stays and no CSP applies
const cspNonce = document.querySelector<HTMLMetaElement>('meta[name="csp-nonce"]')?.content

export const THEME_STORAGE_KEY = 'pythia.theme'

export type ThemeName = 'dark' | 'light'

export function storedTheme(): ThemeName {
  try {
    return localStorage.getItem(THEME_STORAGE_KEY) === 'light' ? 'light' : 'dark'
  } catch {
    return 'dark'
  }
}

export function createAppVuetify(defaultTheme: ThemeName = storedTheme()) {
  return createVuetify({
    icons: { defaultSet: 'mdi', aliases, sets: { mdi } },
    theme: { defaultTheme, cspNonce },
    defaults: {
      global: { ripple: true },
    },
  })
}
