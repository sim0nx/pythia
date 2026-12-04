import '@fontsource/inter/400.css'
import '@fontsource/inter/500.css'
import '@fontsource/inter/700.css'
import '@fontsource/jetbrains-mono/400.css'

import { createPinia } from 'pinia'
import { createApp } from 'vue'

import App from '@/App.vue'
import { createAppI18n } from '@/plugins/i18n'
import { createAppVuetify } from '@/plugins/vuetify'
import { createAppRouter } from '@/router'

createApp(App).use(createPinia()).use(createAppRouter()).use(createAppI18n()).use(createAppVuetify()).mount('#app')
