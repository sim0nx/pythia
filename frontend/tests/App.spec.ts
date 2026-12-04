import { mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { describe, expect, it } from 'vitest'

import App from '@/App.vue'
import { createAppI18n } from '@/plugins/i18n'
import { createAppVuetify, THEME_STORAGE_KEY } from '@/plugins/vuetify'
import { createAppRouter } from '@/router'

class ResizeObserverStub {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}
globalThis.ResizeObserver = ResizeObserverStub

async function mountApp() {
  const router = createAppRouter()
  const vuetify = createAppVuetify()
  await router.push('/')
  await router.isReady()
  const wrapper = mount(
    { template: '<v-layout><App /></v-layout>', components: { App } },
    {
      global: { plugins: [createPinia(), router, createAppI18n(), vuetify] },
    },
  )
  return { wrapper, vuetify }
}

describe('App', () => {
  it('renders the home page in the dark theme by default', async () => {
    localStorage.clear()
    const { wrapper, vuetify } = await mountApp()
    expect(wrapper.text()).toContain('Private Python package index')
    expect(vuetify.theme.global.name.value).toBe('dark')
  })

  it('toggles to light and remembers the choice', async () => {
    localStorage.clear()
    const { wrapper, vuetify } = await mountApp()
    await wrapper.get('[data-test="theme-toggle"]').trigger('click')
    expect(vuetify.theme.global.name.value).toBe('light')
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('light')
  })
})
