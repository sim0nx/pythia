import { createRouter, createWebHistory, type RouteLocationRaw } from 'vue-router'

import { onUnauthorized } from '@/api/client'
import type { GlobalPermission } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { useInstanceStore } from '@/stores/instance'

declare module 'vue-router' {
  interface RouteMeta {
    /** The login page: only without a session. */
    public?: boolean
    /** Index pages (home, search, projects): anonymous visitors may see them in public read mode. */
    index?: boolean
    /** Reachable while the session is restricted (forced password change, MFA enrollment). */
    allowRestricted?: boolean
    /** Global permission needed for the page (admin implies all). */
    permission?: GlobalPermission
  }
}

export const router = createRouter({
  history: createWebHistory(),
  // the project pages share the paths of pypi.org: /project/<name>/ and /project/<name>/<version>/
  strict: false,
  routes: [
    { path: '/login', name: 'login', component: () => import('@/views/LoginView.vue'), meta: { public: true } },
    {
      path: '/',
      component: () => import('@/layouts/AppLayout.vue'),
      children: [
        { path: '', name: 'home', component: () => import('@/views/index/HomeView.vue'), meta: { index: true } },
        { path: 'search/', alias: 'search', name: 'search', component: () => import('@/views/index/SearchView.vue'), meta: { index: true } },
        {
          path: 'project/:name/:version?/',
          name: 'project',
          component: () => import('@/views/project/ProjectView.vue'),
          props: true,
          meta: { index: true },
        },
        { path: 'dashboard', name: 'dashboard', component: () => import('@/views/DashboardView.vue') },
        { path: 'my-projects', name: 'my-projects', component: () => import('@/views/MyProjectsView.vue') },
        { path: 'admin/users', name: 'users', component: () => import('@/views/admin/UsersView.vue'), meta: { permission: 'user.manage' } },
        { path: 'admin/users/:id', name: 'user', component: () => import('@/views/admin/UserView.vue'), props: true, meta: { permission: 'user.manage' } },
        { path: 'admin/roles', name: 'roles', component: () => import('@/views/admin/RolesView.vue'), meta: { permission: 'user.manage' } },
        { path: 'admin/groups', name: 'groups', component: () => import('@/views/admin/GroupsView.vue'), meta: { permission: 'user.manage' } },
        {
          path: 'admin/service-accounts',
          name: 'service-accounts',
          component: () => import('@/views/admin/ServiceAccountsView.vue'),
          meta: { permission: 'user.manage' },
        },
        // connection settings need admin, policies policy.manage; the page shows what the user may change
        { path: 'admin/upstream', name: 'upstream', component: () => import('@/views/admin/UpstreamView.vue'), meta: { permission: 'policy.manage' } },
        { path: 'admin/cache', name: 'cache', component: () => import('@/views/admin/CacheView.vue'), meta: { permission: 'cache.manage' } },
        { path: 'admin/retention', name: 'retention', component: () => import('@/views/admin/RetentionView.vue'), meta: { permission: 'admin' } },
        { path: 'admin/audit', name: 'audit', component: () => import('@/views/admin/AuditView.vue'), meta: { permission: 'audit.read' } },
        // security and UI settings need admin, role mappings user.manage; the page shows what the user may change
        { path: 'admin/settings', name: 'settings', component: () => import('@/views/admin/SettingsView.vue'), meta: { permission: 'user.manage' } },
        { path: 'profile', name: 'profile', component: () => import('@/views/profile/ProfileView.vue'), meta: { allowRestricted: true } },
        { path: ':pathMatch(.*)*', name: 'not-found', component: () => import('@/views/NotFoundView.vue'), meta: { index: true } },
      ],
    },
  ],
})

router.beforeEach(async (to): Promise<RouteLocationRaw | true> => {
  const auth = useAuthStore()
  const instance = useInstanceStore()
  if (!auth.loaded) await auth.refresh()
  if (to.meta.index && !auth.loggedIn) await instance.load().catch(() => null)

  // OIDC account linking returns to the success redirect ("/") with ?linked=1
  if (to.name === 'home' && to.query.linked) return { name: 'profile', query: { tab: 'security', linked: '1' } }

  if (to.meta.public) {
    if (!auth.loggedIn) return true
    // a failed OIDC link redirects to the login page while the user is still signed in
    if (to.query.error) return { name: 'profile', query: { tab: 'security', error: to.query.error } }
    return typeof to.query.next === 'string' && to.query.next.startsWith('/') && !to.query.next.startsWith('//') ? to.query.next : { name: 'home' }
  }
  if (!auth.loggedIn) {
    if (to.meta.index && instance.publicIndex) return true
    return { name: 'login', query: to.fullPath !== '/' ? { next: to.fullPath } : {} }
  }
  if (auth.restriction && !to.meta.allowRestricted) return { name: 'profile', query: { tab: auth.restriction === 'password_change' ? 'account' : 'security' } }
  if (to.meta.permission && !auth.can(to.meta.permission)) return { name: 'home' }
  return true
})

// a lazily loaded page failed to load (e.g. its chunk is gone after a deployment): reload once to get the new index
const CHUNK_RELOAD_KEY = 'pythia.chunk-reload'

router.onError((error, to) => {
  const chunkError = /dynamically imported module|Importing a module script failed|error loading dynamically/i.test(String(error))
  if (!chunkError) return
  try {
    if (sessionStorage.getItem(CHUNK_RELOAD_KEY) === to.fullPath) return
    sessionStorage.setItem(CHUNK_RELOAD_KEY, to.fullPath)
  } catch {
    return
  }
  window.location.assign(to.fullPath)
})

router.afterEach((to, from) => {
  // a new page starts at the top (query changes such as search pages or tabs keep the position)
  if (to.path !== from.path) window.scrollTo({ top: 0 })
  try {
    sessionStorage.removeItem(CHUNK_RELOAD_KEY)
  } catch {
    // ignore
  }
})

onUnauthorized(() => {
  const auth = useAuthStore()
  if (!auth.loggedIn) return
  auth.clear()
  void router.push({ name: 'login', query: { expired: '1' } })
})
