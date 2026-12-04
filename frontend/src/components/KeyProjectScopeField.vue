<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api } from '@/api/client'
import type { MyProject, ProjectScope, ProjectSummary } from '@/api/types'

/**
 * The projects a key may upload to: every project the owner may upload to, or only those listed. Names of projects
 * that do not exist yet are allowed (a first upload creates the project).
 */
const props = defineProps<{ mine?: boolean }>()
const scope = defineModel<ProjectScope>({ required: true })

const { t } = useI18n()
const suggestions = ref<string[]>([])

const limited = computed({
  get: () => scope.value !== null,
  set: (value: boolean) => (scope.value = value ? [] : null),
})

onMounted(async () => {
  try {
    const items = props.mine ? await api.get<MyProject[]>('/me/projects') : await api.get<ProjectSummary[]>('/projects')
    suggestions.value = items.map((item) => item.normalized_name)
  } catch {
    suggestions.value = []
  }
})
</script>

<template>
  <div>
    <v-switch v-model="limited" color="primary" density="compact" hide-details :label="t('profile.apiKeys.limitProjects')" />
    <v-combobox
      v-if="scope !== null"
      v-model="scope"
      :items="suggestions"
      :label="t('profile.apiKeys.projects')"
      :hint="t('profile.apiKeys.projectsHint')"
      persistent-hint
      multiple
      chips
      closable-chips
      class="mt-2"
    />
  </div>
</template>
