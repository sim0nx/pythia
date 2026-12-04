<script setup lang="ts">
import { mdiPackageVariant, mdiPlus } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import type { MyProject, Project } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import PageHeader from '@/components/PageHeader.vue'
import { useFormat } from '@/composables/format'
import { requiredLabel } from '@/composables/required'
import { useAuthStore } from '@/stores/auth'
import { useNotifyStore } from '@/stores/notify'

/** "Your projects" (D63): projects the user owns or maintains, directly or through a group; new (empty) projects. */
const { t } = useI18n()
const { date } = useFormat()
const auth = useAuthStore()
const notify = useNotifyStore()
const router = useRouter()
const canCreate = computed(() => auth.can('project.create'))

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

// --- new project: registered empty, the creator becomes its owner (uploads add releases later) -------------------------
const createOpen = ref(false)
const newName = ref('')
const createError = ref('')
const creating = ref(false)

function openCreate(): void {
  newName.value = ''
  createError.value = ''
  createOpen.value = true
}

async function create(): Promise<void> {
  creating.value = true
  createError.value = ''
  try {
    const project = await api.post<Project>('/projects', { name: newName.value.trim() })
    createOpen.value = false
    notify.success(t('myProjects.created', { name: project.name }))
    await router.push({ name: 'project', params: { name: project.normalized_name }, query: { tab: 'manage' } })
  } catch (err) {
    createError.value = errorMessage(err)
  } finally {
    creating.value = false
  }
}
</script>

<template>
  <page-header :title="t('myProjects.title')" :subtitle="t('myProjects.subtitle')">
    <template v-if="canCreate" #actions>
      <v-btn color="primary" :prepend-icon="mdiPlus" @click="openCreate">{{ t('myProjects.create') }}</v-btn>
    </template>
  </page-header>
  <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
  <v-skeleton-loader v-if="!projects && !error" type="table" />
  <empty-state v-else-if="projects && !projects.length" :icon="mdiPackageVariant" :title="canCreate ? t('myProjects.noneCreate') : t('myProjects.none')" />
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

  <v-dialog v-model="createOpen" max-width="520">
    <v-card :title="t('myProjects.createTitle')">
      <v-form @submit.prevent="create">
        <v-card-text>
          <v-alert v-if="createError" type="error" variant="tonal" class="mb-4" :text="createError" />
          <p class="text-body-2 text-medium-emphasis mb-4">{{ t('myProjects.createIntro') }}</p>
          <v-text-field
            v-model="newName"
            :label="requiredLabel(t('myProjects.name'))"
            :hint="t('myProjects.nameHint')"
            persistent-hint
            autofocus
            maxlength="200"
            class="mono"
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="createOpen = false">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="primary" :loading="creating" :disabled="!newName.trim()">{{ t('common.create') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>
</template>
