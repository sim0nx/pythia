<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { RetentionResult } from '@/api/types'
import { useFormat } from '@/composables/format'

/** The releases a retention run deletes (or deleted). */
const props = defineProps<{ result: RetentionResult; showProject?: boolean }>()

const { t } = useI18n()
const { bytes, date } = useFormat()

const headers = computed(() => [
  ...(props.showProject ? [{ title: t('retention.columns.project'), key: 'project' }] : []),
  { title: t('retention.columns.version'), key: 'version' },
  { title: t('retention.columns.files'), key: 'files', align: 'end' as const },
  { title: t('retention.columns.size'), key: 'size', align: 'end' as const },
  { title: t('retention.columns.uploaded'), key: 'uploaded_at' },
  { title: t('retention.columns.lastDownload'), key: 'last_download_at' },
  { title: t('retention.columns.reasons'), key: 'reasons', sortable: false },
])
</script>

<template>
  <p v-if="!result.releases.length" class="text-medium-emphasis">{{ t('retention.nothing') }}</p>
  <template v-else>
    <p class="text-body-2 mb-2">{{ t('retention.previewSummary', { count: result.releases.length, size: bytes(result.bytes) }) }}</p>
    <v-data-table :headers="headers" :items="result.releases" density="compact" :items-per-page="10">
      <template #[`item.project`]="{ value }">
        <router-link :to="{ name: 'project', params: { name: value } }">{{ value }}</router-link>
      </template>
      <template #[`item.version`]="{ value }"
        ><span class="mono">{{ value }}</span></template
      >
      <template #[`item.size`]="{ value }">{{ bytes(value) }}</template>
      <template #[`item.uploaded_at`]="{ value }">{{ date(value) }}</template>
      <template #[`item.last_download_at`]="{ value }">{{ date(value) }}</template>
      <template #[`item.reasons`]="{ value }">
        <v-chip v-for="reason in value" :key="reason" size="x-small" class="mr-1">{{ t(`retention.reasons.${reason}`) }}</v-chip>
      </template>
    </v-data-table>
  </template>
</template>
