<script setup lang="ts">
import { mdiThemeLightDark } from '@mdi/js'
import { useI18n } from 'vue-i18n'
import { useTheme } from 'vuetify'

import { THEME_STORAGE_KEY } from '@/plugins/vuetify'

const { t } = useI18n()
const theme = useTheme()

async function toggleTheme(): Promise<void> {
  const next = theme.global.current.value.dark ? 'light' : 'dark'
  await theme.change(next)
  try {
    localStorage.setItem(THEME_STORAGE_KEY, next)
  } catch {
    // Storage unavailable (private mode): the choice lasts for this page only.
  }
}
</script>

<template>
  <v-app>
    <v-app-bar density="compact">
      <v-app-bar-title>{{ t('app.title') }}</v-app-bar-title>
      <v-btn :icon="mdiThemeLightDark" :aria-label="t('app.toggleTheme')" data-test="theme-toggle" @click="toggleTheme" />
    </v-app-bar>
    <v-main>
      <router-view />
    </v-main>
  </v-app>
</template>

<style>
:root {
  --v-font-family: 'Inter', sans-serif;
}
body,
.v-application {
  font-family: 'Inter', sans-serif;
}
code,
pre,
kbd {
  font-family: 'JetBrains Mono', monospace;
}
</style>
