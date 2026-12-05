<script setup lang="ts">
import { mdiAlertOctagon, mdiShieldAlert } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { CacheProjectReport, CachedVersion } from '@/api/types'
import { useFormat } from '@/composables/format'

/** What is in use of one upstream project (D79), shown in its expanded row: versions with license, advisories,
 * requests; dependencies and dependents (selecting one opens its row). */
const props = defineProps<{ name: string }>()
const emit = defineEmits<{ open: [name: string] }>()

const { t } = useI18n()
const { bytes, date, dateTime, number } = useFormat()

const report = ref<CacheProjectReport | null>(null)
const error = ref<string | null>(null)
const loading = ref(false)

watch(
  () => props.name,
  async (name) => {
    report.value = null
    error.value = null
    loading.value = true
    try {
      report.value = await api.get<CacheProjectReport>(`/cache/projects/${encodeURIComponent(name)}`)
    } catch (err) {
      error.value = errorMessage(err)
    } finally {
      loading.value = false
    }
  },
  { immediate: true },
)

const headers = computed(() => [
  { title: t('admin.cache.columns.version'), key: 'version', sortable: false },
  { title: t('admin.cache.columns.license'), key: 'licenses', sortable: false },
  { title: t('admin.cache.columns.advisories'), key: 'advisories', sortable: false },
  { title: t('admin.cache.columns.requests'), key: 'requests', align: 'end' as const, sortable: false },
  { title: t('admin.cache.columns.size'), key: 'size', align: 'end' as const, sortable: false },
  { title: t('admin.cache.columns.requiresPython'), key: 'requires_python', sortable: false },
  { title: t('admin.cache.columns.firstCached'), key: 'first_cached_at', sortable: false },
  { title: t('admin.cache.columns.lastDownload'), key: 'last_download_at', sortable: false },
  { title: '', key: 'data-table-expand', sortable: false },
])

function advisoryUrl(id: string): string {
  return `https://osv.dev/vulnerability/${encodeURIComponent(id)}`
}

function rawLicense(version: CachedVersion): string[] {
  const raw = version.license_raw as { expression?: string | null; license?: string | null; classifiers?: string[] } | null
  if (!raw) return []
  return [raw.expression ? `License-Expression: ${raw.expression}` : '', raw.license ? `License: ${raw.license}` : '', ...(raw.classifiers ?? [])].filter(
    Boolean,
  )
}
</script>

<template>
  <div class="py-3">
    <v-progress-linear v-if="loading" indeterminate class="mb-2" />
    <div>
      <v-alert v-if="error" type="error" variant="tonal" :text="error" />
      <template v-if="report">
        <v-alert v-if="report.pending" type="info" variant="tonal" density="compact" class="mb-3" :text="t('admin.cache.pending', { n: report.pending })" />
        <p class="mb-3">
          <span v-if="report.versions[0]?.summary">{{ report.versions[0].summary }} · </span>
          <span class="text-medium-emphasis">{{ t('admin.cache.latest', { version: report.latest_version ?? '–' }) }}</span>
        </p>
        <v-data-table
          class="bg-transparent"
          :headers="headers"
          :items="report.versions"
          item-value="version"
          density="compact"
          show-expand
          :items-per-page="-1"
          hide-default-footer
        >
          <template #[`item.version`]="{ item }">
            <span class="mono">{{ item.version }}</span>
            <v-chip v-if="item.yanked" size="x-small" color="warning" class="ml-2">{{ t('admin.cache.yankedChip') }}</v-chip>
          </template>
          <template #[`item.licenses`]="{ item }">
            <span v-if="!item.licenses.length" class="text-medium-emphasis">{{ t('admin.cache.notAnalysed') }}</span>
            <v-chip v-for="license in item.licenses" :key="license" size="x-small" class="mr-1">{{ license }}</v-chip>
          </template>
          <template #[`item.advisories`]="{ item }">
            <v-chip
              v-for="advisory in item.advisories"
              :key="advisory.id"
              size="x-small"
              :color="advisory.malicious ? 'error' : 'warning'"
              :prepend-icon="advisory.malicious ? mdiAlertOctagon : mdiShieldAlert"
              :href="advisoryUrl(advisory.id)"
              target="_blank"
              rel="noopener noreferrer"
              :title="advisory.summary ?? advisory.id"
              class="mr-1"
              >{{ advisory.id }}</v-chip
            >
          </template>
          <template #[`item.requests`]="{ value }">{{ number(value) }}</template>
          <template #[`item.size`]="{ value }">{{ bytes(value) }}</template>
          <template #[`item.requires_python`]="{ value }"
            ><span class="mono text-body-2">{{ (value as string[]).join(', ') }}</span></template
          >
          <template #[`item.first_cached_at`]="{ value }">{{ date(value) }}</template>
          <template #[`item.last_download_at`]="{ value }">{{ dateTime(value) }}</template>
          <template #expanded-row="{ columns, item }">
            <tr>
              <td :colspan="columns.length" class="py-2">
                <div v-for="file in item.files" :key="file.filename" class="text-body-2">
                  <span class="mono">{{ file.filename }}</span>
                  · {{ bytes(file.size ?? 0) }} · {{ t('admin.cache.requestsN', { n: number(file.requests) }) }}
                  <span v-if="file.yanked_reason"> · {{ t('admin.cache.yankedBecause', { reason: file.yanked_reason }) }}</span>
                </div>
                <div v-for="line in rawLicense(item)" :key="line" class="text-caption text-medium-emphasis mono">{{ line }}</div>
              </td>
            </tr>
          </template>
        </v-data-table>

        <v-row class="mt-4">
          <v-col cols="12" md="6">
            <div class="text-subtitle-2 mb-1">{{ t('admin.cache.dependencies') }}</div>
            <span v-if="!report.dependencies.length" class="text-medium-emphasis">{{ t('admin.cache.noneKnown') }}</span>
            <v-chip
              v-for="item in report.dependencies"
              :key="item.name"
              size="small"
              class="mr-1 mb-1"
              :variant="item.cached ? 'tonal' : 'outlined'"
              :disabled="!item.cached"
              :title="item.optional ? t('admin.cache.optional') : undefined"
              @click="emit('open', item.name)"
              >{{ item.name }}{{ item.optional ? ' *' : '' }}</v-chip
            >
          </v-col>
          <v-col cols="12" md="6">
            <div class="text-subtitle-2 mb-1">{{ t('admin.cache.dependents') }}</div>
            <span v-if="!report.dependents.length" class="text-medium-emphasis">{{ t('admin.cache.noneKnown') }}</span>
            <v-chip
              v-for="item in report.dependents"
              :key="item.name"
              size="small"
              class="mr-1 mb-1"
              variant="tonal"
              :title="item.optional ? t('admin.cache.optional') : undefined"
              @click="emit('open', item.name)"
              >{{ item.name }}{{ item.optional ? ' *' : '' }}</v-chip
            >
          </v-col>
        </v-row>
        <p class="text-caption text-medium-emphasis mt-2">{{ t('admin.cache.optionalHint') }}</p>
      </template>
    </div>
  </div>
</template>
