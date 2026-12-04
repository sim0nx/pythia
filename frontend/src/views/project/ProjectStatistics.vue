<script setup lang="ts">
import { mdiDownload, mdiFileOutline, mdiTrendingUp } from '@mdi/js'
import type { EChartsOption } from 'echarts'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { ProjectStats } from '@/api/types'
import EChart from '@/components/EChart.vue'
import PeriodSelect from '@/components/PeriodSelect.vue'
import StatTile from '@/components/StatTile.vue'
import { useFormat } from '@/composables/format'

/** Downloads of one project (signed-in users): per day, totals and the most downloaded files. Counts only (D61). */
const props = defineProps<{ project: string }>()

const { t } = useI18n()
const { number } = useFormat()

const days = ref(30)
const stats = ref<ProjectStats | null>(null)
const error = ref('')

async function load(): Promise<void> {
  error.value = ''
  try {
    stats.value = await api.get<ProjectStats>(`/stats/projects/${encodeURIComponent(props.project)}`, { query: { days: days.value } })
  } catch (err) {
    error.value = errorMessage(err)
  }
}
watch([() => props.project, days], load, { immediate: true })

const perDay = computed(() => stats.value?.downloads.map((day) => day.local + day.cache) ?? [])
const average = computed(() => (perDay.value.length ? (stats.value?.total ?? 0) / perDay.value.length : 0))
const busiest = computed(() => Math.max(0, ...perDay.value))

/** The version in a distribution filename: `name-1.0-py3-none-any.whl`, `name-1.0.tar.gz`. */
function versionOf(filename: string): string {
  const stem = filename.replace(/\.(whl|tar\.gz|zip)$/, '')
  const parts = stem.split('-')
  return (filename.endsWith('.whl') ? parts[1] : parts[parts.length - 1]) ?? ''
}

const option = computed<EChartsOption>(() => ({
  tooltip: { trigger: 'axis' },
  grid: { left: 40, right: 16, top: 16, bottom: 32 },
  xAxis: { type: 'category', data: stats.value?.downloads.map((day) => day.day) ?? [] },
  yAxis: { type: 'value', minInterval: 1 },
  series: [{ name: t('project.stats.downloads'), type: 'bar', data: perDay.value }],
}))
</script>

<template>
  <div>
    <div class="d-flex flex-wrap align-center ga-3 mb-4">
      <span class="text-body-2 text-medium-emphasis flex-grow-1">{{ t('project.stats.intro') }}</span>
      <period-select v-model="days" />
    </div>
    <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
    <v-skeleton-loader v-if="!stats && !error" type="card" />
    <template v-if="stats">
      <v-row class="mb-2">
        <v-col cols="12" sm="4">
          <stat-tile :label="t('project.stats.total', { n: stats.days })" :value="number(stats.total)" :icon="mdiDownload" :spark="perDay" />
        </v-col>
        <v-col cols="12" sm="4">
          <stat-tile :label="t('project.stats.average')" :value="number(Math.round(average * 10) / 10)" :icon="mdiTrendingUp" />
        </v-col>
        <v-col cols="12" sm="4">
          <stat-tile :label="t('project.stats.busiest')" :value="number(busiest)" :icon="mdiFileOutline" />
        </v-col>
      </v-row>
      <v-card :title="t('project.stats.perDay')" class="mb-4">
        <v-card-text><e-chart :option="option" :label="t('project.stats.perDay')" /></v-card-text>
      </v-card>
      <v-card :title="t('project.stats.topFiles')">
        <v-card-text>
          <p v-if="!stats.files.length" class="text-medium-emphasis mb-0">{{ t('project.stats.none') }}</p>
          <v-table v-else density="compact">
            <thead>
              <tr>
                <th>{{ t('project.stats.file') }}</th>
                <th>{{ t('project.stats.version') }}</th>
                <th class="text-end">{{ t('project.stats.downloads') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in stats.files" :key="item.filename">
                <td class="mono text-body-2">{{ item.filename }}</td>
                <td class="mono text-body-2">{{ versionOf(item.filename) }}</td>
                <td class="text-end mono">{{ number(item.downloads) }}</td>
              </tr>
            </tbody>
          </v-table>
        </v-card-text>
      </v-card>
    </template>
  </div>
</template>
