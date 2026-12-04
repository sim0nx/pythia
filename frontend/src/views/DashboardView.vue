<script setup lang="ts">
import { mdiCloudDownload, mdiDatabase, mdiDownload, mdiHarddisk, mdiPackageVariant } from '@mdi/js'
import type { EChartsOption } from 'echarts'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { StatsOverview } from '@/api/types'
import EChart from '@/components/EChart.vue'
import PageHeader from '@/components/PageHeader.vue'
import PeriodSelect from '@/components/PeriodSelect.vue'
import StatTile from '@/components/StatTile.vue'
import { useFormat } from '@/composables/format'

/** Signed-in overview (D62): contents, downloads (local and upstream), cache traffic, top projects; counts only (D61). */
const { t } = useI18n()
const { bytes, number } = useFormat()

const days = ref(30)
const stats = ref<StatsOverview | null>(null)
const error = ref('')

async function load(): Promise<void> {
  error.value = ''
  try {
    stats.value = await api.get<StatsOverview>('/stats/overview', { query: { days: days.value } })
  } catch (err) {
    error.value = errorMessage(err)
  }
}
watch(days, load, { immediate: true })

const sum = (values: number[]): number => values.reduce((total, value) => total + value, 0)
const localDownloads = computed(() => sum(stats.value?.downloads.map((day) => day.local) ?? []))
const cacheDownloads = computed(() => sum(stats.value?.downloads.map((day) => day.cache) ?? []))
const hits = computed(() => sum(stats.value?.traffic.map((day) => day.hits) ?? []))
const misses = computed(() => sum(stats.value?.traffic.map((day) => day.misses) ?? []))
const upstreamBytes = computed(() => sum(stats.value?.traffic.map((day) => day.upstream_bytes) ?? []))
const hitRate = computed(() => (hits.value + misses.value ? `${String(Math.round((100 * hits.value) / (hits.value + misses.value)))} %` : '—'))

const downloadsOption = computed<EChartsOption>(() => ({
  tooltip: { trigger: 'axis' },
  legend: { bottom: 0 },
  grid: { left: 40, right: 16, top: 16, bottom: 48 },
  xAxis: { type: 'category', data: stats.value?.downloads.map((day) => day.day) ?? [] },
  yAxis: { type: 'value', minInterval: 1 },
  series: [
    { name: t('dashboard.local'), type: 'bar', stack: 'downloads', data: stats.value?.downloads.map((day) => day.local) ?? [] },
    { name: t('dashboard.cached'), type: 'bar', stack: 'downloads', data: stats.value?.downloads.map((day) => day.cache) ?? [] },
  ],
}))

const trafficOption = computed<EChartsOption>(() => ({
  tooltip: { trigger: 'axis' },
  legend: { bottom: 0 },
  grid: { left: 40, right: 16, top: 16, bottom: 48 },
  xAxis: { type: 'category', data: stats.value?.traffic.map((day) => day.day) ?? [] },
  yAxis: { type: 'value', minInterval: 1 },
  series: [
    { name: t('dashboard.hits'), type: 'line', smooth: true, showSymbol: false, data: stats.value?.traffic.map((day) => day.hits) ?? [] },
    { name: t('dashboard.misses'), type: 'line', smooth: true, showSymbol: false, data: stats.value?.traffic.map((day) => day.misses) ?? [] },
  ],
}))
</script>

<template>
  <page-header :title="t('dashboard.title')" :subtitle="t('dashboard.subtitle')">
    <template #actions><period-select v-model="days" /></template>
  </page-header>
  <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
  <v-skeleton-loader v-if="!stats && !error" type="card@3" />

  <template v-if="stats">
    <v-row class="mb-2">
      <v-col cols="12" sm="6" lg="3">
        <stat-tile
          :label="t('dashboard.projects')"
          :value="number(stats.contents.projects)"
          :icon="mdiPackageVariant"
          :hint="`${number(stats.contents.releases)} ${t('dashboard.releases')}`"
        />
      </v-col>
      <v-col cols="12" sm="6" lg="3">
        <stat-tile
          :label="t('dashboard.storage')"
          :value="bytes(stats.contents.bytes)"
          :icon="mdiHarddisk"
          :hint="`${number(stats.contents.files)} ${t('dashboard.files')}`"
        />
      </v-col>
      <v-col cols="12" sm="6" lg="3">
        <stat-tile
          :label="t('dashboard.cache')"
          :value="bytes(stats.contents.cached_bytes)"
          :icon="mdiDatabase"
          :hint="t('dashboard.cachedFiles', { n: number(stats.contents.cached_files) })"
        />
      </v-col>
      <v-col cols="12" sm="6" lg="3">
        <stat-tile
          :label="t('dashboard.downloads')"
          :value="number(localDownloads + cacheDownloads)"
          :icon="mdiDownload"
          :hint="`${t('dashboard.local')} ${number(localDownloads)} · ${t('dashboard.cached')} ${number(cacheDownloads)}`"
          :spark="stats.downloads.map((day) => day.local + day.cache)"
        />
      </v-col>
    </v-row>

    <v-row>
      <v-col cols="12" lg="8">
        <v-card :title="t('dashboard.downloadsPerDay')">
          <v-card-text><e-chart :option="downloadsOption" :label="t('dashboard.downloadsPerDay')" /></v-card-text>
        </v-card>
      </v-col>
      <v-col cols="12" lg="4">
        <v-card :title="t('dashboard.topProjects')" class="h-100">
          <v-card-text>
            <p v-if="!stats.top_projects.length" class="text-medium-emphasis">{{ t('dashboard.noDownloads') }}</p>
            <v-table v-else density="compact">
              <tbody>
                <tr v-for="item in stats.top_projects" :key="`${item.source}:${item.project}`">
                  <td>
                    <router-link v-if="item.source === 'local'" :to="{ name: 'project', params: { name: item.project } }">{{ item.project }}</router-link>
                    <span v-else>{{ item.project }}</span>
                  </td>
                  <td class="text-medium-emphasis text-caption">{{ item.source === 'local' ? t('dashboard.local') : t('dashboard.cached') }}</td>
                  <td class="text-end mono">{{ number(item.downloads) }}</td>
                </tr>
              </tbody>
            </v-table>
          </v-card-text>
        </v-card>
      </v-col>
      <v-col cols="12" lg="8">
        <v-card :title="t('dashboard.trafficPerDay')">
          <v-card-text><e-chart :option="trafficOption" :label="t('dashboard.trafficPerDay')" /></v-card-text>
        </v-card>
      </v-col>
      <v-col cols="12" lg="4">
        <v-row>
          <v-col cols="12"
            ><stat-tile :label="t('dashboard.hitRate')" :value="hitRate" :icon="mdiDatabase" :hint="`${number(hits)} / ${number(hits + misses)}`"
          /></v-col>
          <v-col cols="12"><stat-tile :label="t('dashboard.upstreamTraffic')" :value="bytes(upstreamBytes)" :icon="mdiCloudDownload" /></v-col>
        </v-row>
      </v-col>
    </v-row>
  </template>
</template>
