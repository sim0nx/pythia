<script setup lang="ts">
import { mdiPackageVariant } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { MyProject } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import PageHeader from '@/components/PageHeader.vue'
import { useFormat } from '@/composables/format'

/** "Your projects" (D63): projects the user owns or maintains, directly or through a group. */
const { t } = useI18n()
const { date } = useFormat()

const projects = ref<MyProject[] | null>(null)
const error = ref('')

const headers = computed(() => [
  { title: t('myProjects.columns.name'), key: 'name' },
  { title: t('myProjects.columns.version'), key: 'latest_version', sortable: false },
  { title: t('myProjects.columns.role'), key: 'role' },
  { title: t('myProjects.columns.status'), key: 'status' },
  { title: t('myProjects.columns.updated'), key: 'updated_at' },
])

onMounted(async () => {
  try {
    projects.value = await api.get<MyProject[]>('/me/projects')
  } catch (err) {
    error.value = errorMessage(err)
  }
})
</script>

<template>
  <page-header :title="t('myProjects.title')" :subtitle="t('myProjects.subtitle')" />
  <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
  <v-skeleton-loader v-if="!projects && !error" type="table" />
  <empty-state v-else-if="projects && !projects.length" :icon="mdiPackageVariant" :title="t('myProjects.none')" />
  <v-card v-else-if="projects">
    <v-data-table :headers="headers" :items="projects" item-value="normalized_name" :sort-by="[{ key: 'updated_at', order: 'desc' }]">
      <template #[`item.name`]="{ item }">
        <router-link :to="{ name: 'project', params: { name: item.normalized_name } }" class="font-weight-medium">{{ item.name }}</router-link>
        <div v-if="item.summary" class="text-caption text-medium-emphasis">{{ item.summary }}</div>
      </template>
      <template #[`item.latest_version`]="{ value }"
        ><span class="mono">{{ value ?? '—' }}</span></template
      >
      <template #[`item.role`]="{ value }"
        ><v-chip size="small">{{ t(`project.manage.roles.${value}`) }}</v-chip></template
      >
      <template #[`item.status`]="{ value }">{{ t(`project.status.${value}`) }}</template>
      <template #[`item.updated_at`]="{ value }">{{ date(value) }}</template>
    </v-data-table>
  </v-card>
</template>
