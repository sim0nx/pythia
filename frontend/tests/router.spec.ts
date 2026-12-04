import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'

// the pages themselves are not under test: every lazily loaded view resolves to the same empty component
const Empty = defineComponent({ render: () => null })
vi.mock('@/layouts/AppLayout.vue', () => ({ default: Empty }))
for (const view of [
  '@/views/LoginView.vue',
  '@/views/index/HomeView.vue',
  '@/views/index/SearchView.vue',
  '@/views/project/ProjectView.vue',
  '@/views/DashboardView.vue',
  '@/views/admin/CacheView.vue',
]) {
  vi.doMock(view, () => ({ default: Empty }))
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

const ME = {
  id: '1',
  email: 'a@example.org',
  full_name: 'A',
  permissions: ['policy.manage'],
  csrf_token: 'c',
  restriction: null,
  auth_method: 'password',
  mfa_required: false,
  mfa_methods: [],
}

describe('router guard', () => {
  const fetchMock = vi.fn<typeof fetch>()

  function serve(readMode: 'public' | 'authenticated', signedIn: boolean): void {
    fetchMock.mockImplementation((input) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
      if (url.startsWith('/api/v1/auth/me')) return Promise.resolve(signedIn ? json(ME) : json({ title: 'Unauthorized', status: 401 }, 401))
      if (url.startsWith('/api/v1/instance')) return Promise.resolve(json({ version: '0', index_url: '/simple/', upload_url: '/legacy/', read_mode: readMode }))
      return Promise.resolve(json({}))
    })
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetModules()
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('scrollTo', () => undefined)
  })

  afterEach(() => {
    fetchMock.mockReset()
    vi.unstubAllGlobals()
  })

  async function visit(path: string): Promise<string> {
    const { router } = await import('@/router')
    await router.push(path)
    return router.currentRoute.value.fullPath
  }

  it('shows index pages to anonymous visitors in public read mode', async () => {
    serve('public', false)
    expect(await visit('/project/web/')).toBe('/project/web/')
  })

  it('sends anonymous visitors to the login page in authenticated read mode', async () => {
    serve('authenticated', false)
    expect(await visit('/project/web/')).toBe('/login?next=/project/web/')
  })

  it('needs a session for the dashboard and a permission for admin pages', async () => {
    serve('public', false)
    expect(await visit('/dashboard')).toBe('/login?next=/dashboard')
    setActivePinia(createPinia())
    vi.resetModules()
    serve('public', true)
    expect(await visit('/admin/cache')).toBe('/')
  })
})
