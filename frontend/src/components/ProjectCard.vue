<script setup lang="ts">
import { useI18n } from 'vue-i18n'

import type { ProjectStatus } from '@/api/types'
import { useFormat } from '@/composables/format'

/** One project in a result list: name, version, date, summary (as pypi.org's search results). */
defineProps<{ name: string; normalizedName: string; version: string | null; summary: string | null; updatedAt: string; status: ProjectStatus }>()

const { t } = useI18n()
const { date } = useFormat()
</script>

<template>
  <v-card :to="{ name: 'project', params: { name: normalizedName } }" class="project-card">
    <v-card-item>
      <div class="d-flex flex-wrap align-baseline ga-2">
        <span class="text-subtitle-1 font-weight-medium">{{ name }}</span>
        <span class="mono text-body-2 text-medium-emphasis">{{ version ?? t('search.noVersion') }}</span>
        <v-chip v-if="status !== 'active'" size="x-small" :color="status === 'quarantined' ? 'error' : 'warning'">{{ t(`project.status.${status}`) }}</v-chip>
        <v-spacer />
        <span class="text-caption text-medium-emphasis">{{ date(updatedAt) }}</span>
      </div>
      <div v-if="summary" class="text-body-2 text-medium-emphasis mt-1">{{ summary }}</div>
    </v-card-item>
  </v-card>
</template>
