<script setup lang="ts">
import { useI18n } from 'vue-i18n'

import type { ProjectScope } from '@/api/types'

/** A key's project scope in a table cell: "all projects" or one chip per project. */
defineProps<{ scope: ProjectScope }>()

const { t } = useI18n()
</script>

<template>
  <span v-if="scope === null" class="text-medium-emphasis">{{ t('profile.apiKeys.allProjects') }}</span>
  <template v-else>
    <v-chip v-for="item in scope" :key="item" size="x-small" class="mr-1 mono">{{ item }}</v-chip>
  </template>
</template>
