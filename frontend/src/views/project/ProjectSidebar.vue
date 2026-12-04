<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ProjectMember, Release } from '@/api/types'
import { credits, groupClassifiers, projectLinks, stringList } from '@/composables/project'

/** pypi.org-style sidebar: links, license, credits, Requires-Python, extras, keywords, classifiers, members. */
const props = defineProps<{ release: Release; members: ProjectMember[] }>()

const { t } = useI18n()

const meta = computed(() => props.release.core_metadata)
const links = computed(() => projectLinks(meta.value))
const license = computed(() => {
  if (typeof meta.value.license_expression === 'string') return meta.value.license_expression
  const fromClassifiers = stringList(meta.value.classifiers)
    .filter((item) => item.startsWith('License :: '))
    .map((item) => item.split(' :: ').pop())
  if (fromClassifiers.length) return fromClassifiers.join(', ')
  // a legacy License field may hold the whole license text: show its first line only
  return typeof meta.value.license === 'string' ? (meta.value.license.split('\n')[0] ?? null) : null
})
const author = computed(() => credits(meta.value.author, meta.value.author_email))
const maintainer = computed(() => credits(meta.value.maintainer, meta.value.maintainer_email))
const extras = computed(() => stringList(meta.value.provides_extra))
const keywords = computed(() => stringList(meta.value.keywords ?? props.release.keywords))
const classifiers = computed(() => groupClassifiers(stringList(meta.value.classifiers)))

function classifierQuery(top: string, rest: string): string {
  return rest === top ? top : `${top} :: ${rest}`
}
</script>

<template>
  <div class="project-sidebar d-flex flex-column ga-5">
    <section v-if="links.length">
      <h3 class="sidebar-title">{{ t('project.sidebar.links') }}</h3>
      <v-list density="compact" class="pa-0 bg-transparent">
        <v-list-item
          v-for="link in links"
          :key="link.url"
          :href="link.url"
          target="_blank"
          rel="noopener noreferrer nofollow"
          :prepend-icon="link.icon"
          :title="link.label"
          rounded="lg"
        />
      </v-list>
    </section>

    <section>
      <h3 class="sidebar-title">{{ t('project.sidebar.meta') }}</h3>
      <dl class="sidebar-meta">
        <template v-if="license">
          <dt>{{ t('project.sidebar.license') }}</dt>
          <dd>{{ license }}</dd>
        </template>
        <template v-if="author">
          <dt>{{ t('project.sidebar.author') }}</dt>
          <dd>{{ author }}</dd>
        </template>
        <template v-if="maintainer">
          <dt>{{ t('project.sidebar.maintainer') }}</dt>
          <dd>{{ maintainer }}</dd>
        </template>
        <template v-if="release.requires_python">
          <dt>Requires-Python</dt>
          <dd class="mono">{{ release.requires_python }}</dd>
        </template>
        <template v-if="extras.length">
          <dt>{{ t('project.sidebar.extras') }}</dt>
          <dd class="mono">{{ extras.join(', ') }}</dd>
        </template>
      </dl>
      <div v-if="keywords.length" class="d-flex flex-wrap ga-1 mt-2" :aria-label="t('project.sidebar.keywords')">
        <v-chip v-for="keyword in keywords" :key="keyword" size="x-small" :to="{ name: 'search', query: { q: keyword } }">{{ keyword }}</v-chip>
      </div>
    </section>

    <section>
      <h3 class="sidebar-title">{{ t('project.sidebar.members') }}</h3>
      <p v-if="!members.length" class="text-body-2 text-medium-emphasis">{{ t('project.sidebar.noMembers') }}</p>
      <div v-for="member in members" :key="member.id" class="text-body-2 d-flex align-center ga-2 mb-1">
        <span>{{ member.label }}</span>
        <v-chip size="x-small">{{ t(`project.manage.roles.${member.role}`) }}</v-chip>
      </div>
    </section>

    <section v-if="classifiers.length">
      <h3 class="sidebar-title">{{ t('project.sidebar.classifiers') }}</h3>
      <div v-for="[top, items] in classifiers" :key="top" class="mb-2">
        <div class="text-body-2 font-weight-medium">{{ top }}</div>
        <ul class="sidebar-classifiers">
          <li v-for="item in items" :key="item">
            <router-link :to="{ name: 'search', query: { c: classifierQuery(top, item) } }">{{ item }}</router-link>
          </li>
        </ul>
      </div>
    </section>
  </div>
</template>

<style scoped>
.sidebar-title {
  font-size: 0.72rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  opacity: 0.7;
  margin-bottom: 6px;
}
.sidebar-meta {
  font-size: 0.875rem;
}
.project-sidebar :deep(.v-list-item-title) {
  white-space: normal;
  overflow-wrap: anywhere;
}
.sidebar-meta dt {
  font-weight: 500;
  margin-top: 6px;
}
.sidebar-meta dd {
  margin: 0;
  word-break: break-word;
}
.sidebar-classifiers {
  list-style: none;
  padding-left: 12px;
  font-size: 0.82rem;
}
.sidebar-classifiers a {
  color: rgb(var(--v-theme-primary));
  text-decoration: none;
}
.sidebar-classifiers a:hover {
  text-decoration: underline;
}
</style>
