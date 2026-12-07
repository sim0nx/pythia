<script setup lang="ts">
import { mdiPackageVariant } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import { ApiError, api, errorMessage } from '@/api/client'
import type { Project, ProjectMember, Release } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import TerminalSnippet from '@/components/TerminalSnippet.vue'
import { useFormat } from '@/composables/format'
import { withoutExternalImages } from '@/composables/project'
import { useAuthStore } from '@/stores/auth'
import { useInstanceStore } from '@/stores/instance'
import ProjectDependencies from '@/views/project/ProjectDependencies.vue'
import ProjectFiles from '@/views/project/ProjectFiles.vue'
import ProjectManage from '@/views/project/ProjectManage.vue'
import ProjectSidebar from '@/views/project/ProjectSidebar.vue'
import ProjectStatistics from '@/views/project/ProjectStatistics.vue'

/** `/project/<name>/` (latest non-yanked release) and `/project/<name>/<version>/`, modelled on pypi.org (5.9). */
const props = defineProps<{ name: string; version?: string }>()

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const instance = useInstanceStore()
const auth = useAuthStore()
const { date } = useFormat()

const project = ref<Project | null>(null)
const release = ref<Release | null>(null)
const members = ref<ProjectMember[]>([])
const missing = ref('')
const error = ref('')
const loading = ref(false)

const TABS = ['description', 'history', 'files', 'dependencies', 'stats', 'manage'] as const
type Tab = (typeof TABS)[number]
const tab = computed<Tab>({
  get: () => ((TABS as readonly string[]).includes(String(route.query.tab)) ? (route.query.tab as Tab) : 'description'),
  set: (value) => void router.replace({ query: { ...route.query, tab: value === 'description' ? undefined : value } }),
})

const latest = computed(() => project.value?.releases.find((item) => !item.yanked) ?? project.value?.releases[0] ?? null)
const shownVersion = computed(() => props.version ?? latest.value?.version ?? null)
// images from other sites only with the admin setting (D36)
const readmeHtml = computed(() => {
  const html = release.value?.readme_html ?? ''
  return instance.instance?.allow_external_images === true ? html : withoutExternalImages(html, window.location.origin)
})
const isLatest = computed(() => !props.version || props.version === latest.value?.version)
const canManage = computed(() => (project.value?.my_actions.length ?? 0) > 0)
const install = computed(() => {
  if (!project.value) return ''
  const spec = isLatest.value ? project.value.name : `${project.value.name}==${shownVersion.value ?? ''}`
  return `pip install --index-url ${instance.instance?.index_url ?? '/simple/'} ${spec}`
})

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  missing.value = ''
  const base = `/projects/${encodeURIComponent(props.name)}`
  try {
    const found = await api.get<Project>(base)
    // non-normalized names lead to the canonical URL, as the simple API does
    if (found.normalized_name !== props.name) {
      await router.replace({ name: 'project', params: { name: found.normalized_name, version: props.version }, query: route.query })
      return
    }
    project.value = found
    const version = props.version ?? found.releases.find((item) => !item.yanked)?.version ?? found.releases[0]?.version
    const [shown, people] = await Promise.all([
      version ? api.get<Release>(`${base}/releases/${encodeURIComponent(version)}`) : Promise.resolve(null),
      api.get<ProjectMember[]>(`${base}/members`),
      instance.load().catch(() => null),
    ])
    release.value = shown
    members.value = people
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      missing.value =
        project.value?.normalized_name === props.name
          ? t('project.versionNotFound', { name: props.name, version: props.version ?? '' })
          : t('project.notFound', { name: props.name })
    } else {
      error.value = errorMessage(err)
    }
  } finally {
    loading.value = false
  }
}

watch(() => [props.name, props.version], load, { immediate: true })

function onDeleted(): void {
  void router.push({ name: 'my-projects' })
}
</script>

<template>
  <v-progress-linear v-if="loading && !project" indeterminate color="primary" />
  <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
  <empty-state v-if="missing" :icon="mdiPackageVariant" :title="missing">
    <v-btn color="primary" :to="{ name: 'search' }">{{ t('nav.search') }}</v-btn>
  </empty-state>

  <template v-else-if="project">
    <section class="project-header mb-6">
      <div class="d-flex flex-wrap align-baseline ga-3">
        <h1 class="text-h4 font-weight-bold">{{ project.name }}</h1>
        <span v-if="shownVersion" class="text-h5 mono text-medium-emphasis">{{ shownVersion }}</span>
        <v-chip v-if="project.status !== 'active'" :color="project.status === 'quarantined' ? 'error' : 'warning'" size="small">{{
          t(`project.status.${project.status}`)
        }}</v-chip>
      </div>
      <p v-if="release?.summary" class="text-body-1 mt-1">{{ release.summary }}</p>
      <p v-if="release" class="text-caption text-medium-emphasis">{{ t('project.released', { date: date(release.created_at) }) }}</p>

      <v-alert v-if="project.status !== 'active'" :type="project.status === 'quarantined' ? 'error' : 'warning'" variant="tonal" class="mt-4">
        {{ t(`project.statusBanner.${project.status}`) }}
        <div v-if="project.status_reason" class="mt-1">{{ t('project.yankedReason', { reason: project.status_reason }) }}</div>
      </v-alert>
      <v-alert v-if="release?.yanked" type="warning" variant="tonal" class="mt-4">
        {{ t('project.yankedBanner') }}
        <div v-if="release.yanked_reason" class="mt-1">{{ t('project.yankedReason', { reason: release.yanked_reason }) }}</div>
      </v-alert>
      <v-alert v-if="!isLatest && latest" type="info" variant="tonal" class="mt-4">
        <router-link :to="{ name: 'project', params: { name: project.normalized_name } }">{{ t('project.newer', { version: latest.version }) }}</router-link>
      </v-alert>

      <terminal-snippet v-if="release" :code="install" class="mt-4 project-install" />
    </section>

    <v-row>
      <v-col cols="12" md="3" order="2" order-md="1">
        <project-sidebar :release="release" :members="members" :latest="isLatest && release?.version === latest?.version" />
      </v-col>
      <v-col cols="12" md="9" order="1" order-md="2">
        <v-tabs v-model="tab" class="mb-4">
          <v-tab value="description">{{ t('project.tabs.description') }}</v-tab>
          <v-tab value="history">{{ t('project.tabs.history') }}</v-tab>
          <v-tab value="files">{{ t('project.tabs.files') }}</v-tab>
          <v-tab v-if="auth.loggedIn && shownVersion" value="dependencies">{{ t('project.tabs.dependencies') }}</v-tab>
          <v-tab v-if="auth.loggedIn" value="stats">{{ t('project.tabs.stats') }}</v-tab>
          <v-tab v-if="canManage" value="manage">{{ t('project.tabs.manage') }}</v-tab>
        </v-tabs>

        <v-window v-model="tab">
          <v-window-item value="description">
            <!-- rendered and sanitized by readme_renderer at upload (D35) -->
            <!-- eslint-disable-next-line vue/no-v-html -->
            <article v-if="readmeHtml" class="readme" v-html="readmeHtml" />
            <p v-else class="text-medium-emphasis">{{ t('project.noReadme') }}</p>
          </v-window-item>

          <v-window-item value="history">
            <p v-if="!project.releases.length" class="text-medium-emphasis">{{ t('project.history.none') }}</p>
            <v-timeline v-else side="end" density="compact" align="start" truncate-line="both">
              <v-timeline-item
                v-for="item in project.releases"
                :key="item.version"
                size="x-small"
                :dot-color="item.version === shownVersion ? 'primary' : item.yanked ? 'warning' : 'surface-variant'"
              >
                <div class="d-flex flex-wrap align-center ga-2">
                  <router-link class="mono font-weight-medium" :to="{ name: 'project', params: { name: project.normalized_name, version: item.version } }">{{
                    item.version
                  }}</router-link>
                  <v-chip v-if="item.yanked" size="x-small" color="warning" :title="item.yanked_reason ?? ''">{{ t('project.yanked') }}</v-chip>
                  <span class="text-caption text-medium-emphasis">{{ date(item.created_at) }}</span>
                </div>
              </v-timeline-item>
            </v-timeline>
          </v-window-item>

          <v-window-item value="files">
            <project-files :files="release?.files ?? []" />
          </v-window-item>

          <v-window-item v-if="auth.loggedIn && shownVersion" value="dependencies">
            <project-dependencies :project="project.normalized_name" :version="shownVersion" />
          </v-window-item>

          <v-window-item v-if="auth.loggedIn" value="stats">
            <project-statistics :project="project.normalized_name" />
          </v-window-item>

          <v-window-item v-if="canManage" value="manage">
            <project-manage :project="project" :release="release" :members="members" @changed="load" @deleted="onDeleted" />
          </v-window-item>
        </v-window>
      </v-col>
    </v-row>
  </template>
</template>

<style scoped>
.project-install {
  max-width: 760px;
}
.readme {
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.readme :deep(img) {
  max-width: 100%;
}
.readme :deep(.readme-image-alt) {
  font-style: italic;
  opacity: 0.7;
}
.readme :deep(pre) {
  padding: 12px 14px;
  border-radius: 8px;
  overflow-x: auto;
  background: rgba(var(--v-theme-on-surface), 0.05);
}
.readme :deep(code) {
  font-size: 0.88em;
}
.readme :deep(h1),
.readme :deep(h2),
.readme :deep(h3) {
  margin: 1.2em 0 0.5em;
  line-height: 1.3;
}
.readme :deep(p),
.readme :deep(ul),
.readme :deep(ol),
.readme :deep(table) {
  margin-bottom: 0.9em;
}
.readme :deep(ul),
.readme :deep(ol) {
  padding-left: 1.6em;
}
.readme :deep(table) {
  border-collapse: collapse;
}
.readme :deep(th),
.readme :deep(td) {
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  padding: 4px 8px;
}
.readme :deep(a) {
  color: rgb(var(--v-theme-primary));
}
</style>
