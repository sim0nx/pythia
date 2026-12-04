<script setup lang="ts">
import { mdiAccountGroup, mdiEmailOutline, mdiRobotOutline } from '@mdi/js'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ProjectMember, Release } from '@/api/types'
import { useFormat } from '@/composables/format'
import { groupClassifiers, type Person, people, projectLinks, stringList } from '@/composables/project'

/**
 * pypi.org-style sidebar: project links, key dates, maintainers, credits, license, requirements, extras, keywords and
 * classifiers. Without a release (an empty project) only the maintainers are shown.
 */
const props = defineProps<{ release: Release | null; members: ProjectMember[]; latest: boolean }>()

const { t } = useI18n()
const { date } = useFormat()

const meta = computed<Record<string, unknown>>(() => props.release?.core_metadata ?? {})
const links = computed(() => projectLinks(meta.value))
const licenseExpression = computed(() => (typeof meta.value.license_expression === 'string' ? meta.value.license_expression : null))
const license = computed(() => {
  if (licenseExpression.value) return null
  const fromClassifiers = stringList(meta.value.classifiers)
    .filter((item) => item.startsWith('License :: '))
    .map((item) => item.split(' :: ').pop())
  if (fromClassifiers.length) return fromClassifiers.join(', ')
  // a legacy License field may hold the whole license text: show its first line only
  return typeof meta.value.license === 'string' ? (meta.value.license.split('\n')[0]?.trim() ?? null) || null : null
})
const authors = computed(() => people(meta.value.author, meta.value.author_email))
const maintainers = computed(() => people(meta.value.maintainer, meta.value.maintainer_email))
const extras = computed(() => stringList(meta.value.provides_extra))
const keywords = computed(() => stringList(meta.value.keywords ?? props.release?.keywords))
const classifiers = computed(() => groupClassifiers(stringList(meta.value.classifiers)))

// --- maintainers: the project's members, as pypi.org lists its maintainers -----------------------------------------
const SHOWN_MEMBERS = 5
const allMembers = ref(false)
const shownMembers = computed(() => (allMembers.value ? props.members : props.members.slice(0, SHOWN_MEMBERS)))

function initials(name: string): string {
  const words = name
    .replace(/@.*/, '')
    .split(/[\s._-]+/)
    .filter(Boolean)
  return ((words[0]?.[0] ?? '') + (words.length > 1 ? (words[words.length - 1]?.[0] ?? '') : '')).toUpperCase() || '?'
}

// a stable colour per member, from a small palette of the theme
const AVATAR_COLORS = ['primary', 'secondary', 'info', 'success', 'warning']
function avatarColor(id: string): string {
  let hash = 0
  for (const char of id) hash = (hash * 31 + char.charCodeAt(0)) >>> 0
  return AVATAR_COLORS[hash % AVATAR_COLORS.length] ?? 'primary'
}

function mailto(person: Person): string | undefined {
  return person.email ? `mailto:${person.email}` : undefined
}

function classifierQuery(top: string, rest: string): string {
  return rest === top ? top : `${top} :: ${rest}`
}
</script>

<template>
  <aside class="project-sidebar">
    <section v-if="links.length" class="sidebar-section">
      <h3 class="sidebar-title">{{ t('project.sidebar.links') }}</h3>
      <div class="sidebar-box">
        <a v-for="link in links" :key="link.url" :href="link.url" target="_blank" rel="noopener noreferrer nofollow" class="sidebar-link">
          <v-icon :icon="link.icon" size="18" />
          <span>{{ link.label }}</span>
        </a>
      </div>
    </section>

    <section v-if="release" class="sidebar-section">
      <h3 class="sidebar-title">{{ t('project.sidebar.keyDates') }}</h3>
      <div class="sidebar-box">
        <div>
          <strong>{{ t('project.sidebar.released') }}</strong> {{ date(release.created_at) }}
        </div>
        <div class="d-flex flex-wrap ga-1 mt-2">
          <v-chip v-if="latest" size="x-small" color="success" variant="flat" label class="text-uppercase font-weight-bold">{{
            t('project.sidebar.latestRelease')
          }}</v-chip>
          <v-chip v-if="release.yanked" size="x-small" color="warning" variant="flat" label class="text-uppercase font-weight-bold">{{
            t('project.yanked')
          }}</v-chip>
        </div>
      </div>
    </section>

    <section class="sidebar-section">
      <h3 class="sidebar-title">{{ t('project.sidebar.maintainers', { n: members.length }, members.length) }}</h3>
      <div class="sidebar-box">
        <p v-if="!members.length" class="text-medium-emphasis mb-0">{{ t('project.sidebar.noMembers') }}</p>
        <div v-for="member in shownMembers" :key="member.id" class="sidebar-member">
          <v-avatar :color="avatarColor(member.subject_id)" size="30" variant="tonal" rounded="lg">
            <v-icon v-if="member.kind === 'group'" :icon="mdiAccountGroup" size="18" />
            <v-icon v-else-if="member.kind === 'service_account'" :icon="mdiRobotOutline" size="18" />
            <span v-else class="text-caption font-weight-bold">{{ initials(member.name) }}</span>
          </v-avatar>
          <div class="sidebar-member__text">
            <a v-if="member.email" :href="`mailto:${member.email}`" :title="member.email">{{ member.name }}</a>
            <span v-else>{{ member.name }}</span>
            <div class="text-caption text-medium-emphasis">
              {{ t(`project.manage.roles.${member.role}`) }}<template v-if="member.kind !== 'user'"> · {{ t(`project.manage.kinds.${member.kind}`) }}</template>
            </div>
          </div>
        </div>
        <button v-if="members.length > SHOWN_MEMBERS" type="button" class="sidebar-more" @click="allMembers = !allMembers">
          {{ allMembers ? t('project.sidebar.fewer') : t('project.sidebar.more', { n: members.length - SHOWN_MEMBERS }) }}
        </button>
      </div>
    </section>

    <section v-if="authors.length || maintainers.length" class="sidebar-section">
      <h3 class="sidebar-title">{{ t('project.sidebar.credits') }}</h3>
      <div v-for="[label, list] in [[t('project.sidebar.author'), authors] as const, [t('project.sidebar.maintainer'), maintainers] as const]" :key="label">
        <p v-if="list.length" class="sidebar-credits">
          <strong>{{ label }}:</strong>{{ ' ' }}
          <template v-for="(person, index) in list" :key="`${person.name ?? ''}${person.email ?? ''}`">
            <span v-if="index">, </span>
            <a v-if="person.email" :href="mailto(person)" :title="person.email" class="sidebar-person"
              >{{ person.name ?? person.email }}<v-icon :icon="mdiEmailOutline" size="14" class="ml-1"
            /></a>
            <span v-else>{{ person.name }}</span>
          </template>
        </p>
      </div>
    </section>

    <section v-if="licenseExpression || license" class="sidebar-section">
      <template v-if="licenseExpression">
        <h3 class="sidebar-title">{{ t('project.sidebar.licenseExpression') }}</h3>
        <p class="mono mb-1">{{ licenseExpression }}</p>
        <a href="https://spdx.org/licenses/" target="_blank" rel="noopener noreferrer" class="sidebar-spdx text-caption">{{ t('project.sidebar.spdx') }}</a>
      </template>
      <template v-else>
        <h3 class="sidebar-title">{{ t('project.sidebar.license') }}</h3>
        <p class="mb-0">{{ license }}</p>
      </template>
    </section>

    <section v-if="release?.requires_python" class="sidebar-section">
      <h3 class="sidebar-title">{{ t('project.sidebar.requires') }}</h3>
      <p class="mb-0">
        Python <span class="mono">{{ release.requires_python }}</span>
      </p>
    </section>

    <section v-if="extras.length" class="sidebar-section">
      <h3 class="sidebar-title">{{ t('project.sidebar.extras') }}</h3>
      <div class="d-flex flex-wrap ga-1">
        <v-chip v-for="extra in extras" :key="extra" size="small" label class="mono">{{ extra }}</v-chip>
      </div>
    </section>

    <section v-if="keywords.length" class="sidebar-section">
      <h3 class="sidebar-title">{{ t('project.sidebar.keywords') }}</h3>
      <div class="d-flex flex-wrap ga-1">
        <v-chip v-for="keyword in keywords" :key="keyword" size="small" :to="{ name: 'search', query: { q: keyword } }">{{ keyword }}</v-chip>
      </div>
    </section>

    <section v-if="classifiers.length" class="sidebar-section">
      <h3 class="sidebar-title">{{ t('project.sidebar.classifiers') }}</h3>
      <div v-for="[top, items] in classifiers" :key="top" class="mb-2">
        <div class="font-weight-medium">{{ top }}</div>
        <ul class="sidebar-classifiers">
          <li v-for="item in items" :key="item">
            <router-link :to="{ name: 'search', query: { c: classifierQuery(top, item) } }">{{ item }}</router-link>
          </li>
        </ul>
      </div>
    </section>
  </aside>
</template>

<style scoped>
.project-sidebar {
  display: flex;
  flex-direction: column;
  gap: 24px;
  font-size: 0.9rem;
}
.sidebar-title {
  font-size: 1rem;
  font-weight: 600;
  margin-bottom: 8px;
}
.sidebar-box {
  padding: 10px 12px;
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  border-radius: 8px;
  background: rgba(var(--v-theme-on-surface), 0.02);
}
.sidebar-link {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
  color: rgb(var(--v-theme-primary));
  text-decoration: none;
  overflow-wrap: anywhere;
}
.sidebar-link:hover,
.sidebar-member a:hover,
.sidebar-person:hover,
.sidebar-spdx:hover,
.sidebar-more:hover,
.sidebar-classifiers a:hover {
  text-decoration: underline;
}
.sidebar-member {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 0;
}
.sidebar-member__text {
  min-width: 0;
  line-height: 1.25;
  overflow-wrap: anywhere;
}
.sidebar-member a,
.sidebar-person,
.sidebar-spdx,
.sidebar-more,
.sidebar-classifiers a {
  color: rgb(var(--v-theme-primary));
  text-decoration: none;
}
.sidebar-more {
  margin-top: 4px;
  padding: 0;
  background: none;
  border: 0;
  cursor: pointer;
  font-size: 0.85rem;
}
.sidebar-credits {
  margin-bottom: 4px;
  overflow-wrap: anywhere;
}
.sidebar-classifiers {
  list-style: none;
  padding-left: 12px;
  font-size: 0.85rem;
}
</style>
