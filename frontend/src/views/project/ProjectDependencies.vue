<script setup lang="ts">
import { mdiAlertCircle, mdiAlertOctagon, mdiShieldAlert, mdiSourceBranch } from '@mdi/js'
import type { EChartsOption, GraphSeriesOption } from 'echarts'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTheme } from 'vuetify'

import { api, errorMessage } from '@/api/client'
import type { DependencyNode, DependencyReport } from '@/api/types'
import EChart from '@/components/EChart.vue'
import StatTile from '@/components/StatTile.vue'

/**
 * Dependency tree of a release for a target (D82-D85): Python version, operating system and extras. Every project gets
 * one version (local first, then cached, then the newest upstream match); conflicts name the ranges that clash.
 */
const props = defineProps<{ project: string; version: string }>()

const { t } = useI18n()
const theme = useTheme()

const report = ref<DependencyReport | null>(null)
const error = ref('')
const loading = ref(false)
const python = ref<string | null>(null)
const platform = ref<DependencyReport['platform']>('linux')
const extras = ref<string[]>([])
const view = ref<'graph' | 'table'>('graph')

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    report.value = await api.get<DependencyReport>(`/projects/${encodeURIComponent(props.project)}/dependencies`, {
      query: { version: props.version, python: python.value ?? undefined, platform: platform.value, extra: extras.value },
    })
    python.value = report.value.python
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}

// another release: its own default Python and extras
watch(
  () => [props.project, props.version],
  () => {
    python.value = null
    extras.value = []
    void load()
  },
  { immediate: true },
)

function retarget(): void {
  void load()
}

const dependencies = computed(() => report.value?.nodes.filter((node) => node.source !== 'root') ?? [])
const direct = computed(() => dependencies.value.filter((node) => node.depth === 1).length)
const problems = computed(() => dependencies.value.filter((node) => node.version === null || node.reason === 'conflict'))
const withAdvisories = computed(() => dependencies.value.filter((node) => node.advisories.length))
const notCached = computed(() => dependencies.value.filter((node) => node.source === 'upstream').length)
const unknownRequirements = computed(() => dependencies.value.filter((node) => node.version !== null && !node.requirements_known))
const licenseSpread = computed(() => {
  const counts = new Map<string, number>()
  for (const node of dependencies.value) {
    const license = node.license ?? t('project.dependencies.unknownLicense')
    counts.set(license, (counts.get(license) ?? 0) + 1)
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
})

type Kind = 'root' | 'problem' | 'advisory' | 'local' | 'cache' | 'upstream'
const KINDS: Kind[] = ['root', 'local', 'cache', 'upstream', 'advisory', 'problem']

function kind(node: DependencyNode): Kind {
  if (node.source === 'root') return node.reason ? 'problem' : 'root'
  if (node.version === null || node.reason === 'conflict') return 'problem'
  if (node.advisories.length) return 'advisory'
  return node.source === 'local' ? 'local' : node.source === 'cache' ? 'cache' : 'upstream'
}

const kindColor = computed<Record<Kind, string>>(() => {
  const colors = theme.current.value.colors
  const [root, local, cache, upstream, advisory, problem] = [colors.primary, colors.secondary, colors.success, colors.info, colors.warning, colors.error].map(
    String,
  )
  return { root, local, cache, upstream, advisory, problem } as Record<Kind, string>
})

function label(node: DependencyNode): string {
  return node.version ? `${node.name} ${node.version}` : node.name
}

function escape(text: string): string {
  return text.replace(/[&<>"']/g, (char) => `&#${String(char.charCodeAt(0))};`)
}

function reasonText(node: DependencyNode): string {
  return node.reason ? t(`project.dependencies.reasons.${node.reason}`) : ''
}

const graphOption = computed<EChartsOption>(() => {
  const nodes = report.value?.nodes ?? []
  const edges = report.value?.edges ?? []
  const byName = new Map(nodes.map((node) => [node.name, node]))
  const requirements = new Map<string, string[]>()
  for (const edge of edges) requirements.set(`${edge.parent} ${edge.child}`, [...(requirements.get(`${edge.parent} ${edge.child}`) ?? []), edge.requirement])
  const textColor = theme.current.value.dark ? 'rgba(255,255,255,0.85)' : 'rgba(0,0,0,0.8)'
  const mono = (text: string): string => `<span style="font-family:monospace">${escape(text)}</span>`
  const series: GraphSeriesOption = {
    type: 'graph',
    layout: 'force',
    roam: true,
    draggable: true,
    force: { repulsion: 220, edgeLength: [60, 140], gravity: 0.08 },
    categories: KINDS.map((item) => ({ name: t(`project.dependencies.kinds.${item}`), itemStyle: { color: kindColor.value[item] } })),
    edgeSymbol: ['none', 'arrow'],
    edgeSymbolSize: 7,
    lineStyle: { opacity: 0.55, curveness: 0.08 },
    label: { show: true, position: 'right', color: textColor, fontSize: 11 },
    emphasis: { focus: 'adjacency' },
    data: nodes.map((node) => ({
      name: node.name,
      category: KINDS.indexOf(kind(node)),
      symbolSize: node.source === 'root' ? 26 : Math.max(9, 18 - node.depth * 3),
      label: { formatter: label(node) },
    })),
    links: edges.map((edge) => ({ source: edge.parent, target: edge.child, lineStyle: edge.extra ? { type: 'dashed' } : {} })),
  }
  return {
    tooltip: {
      confine: true,
      formatter: (params: unknown) => {
        const data = (params as { data?: { name?: string; source?: string; target?: string } }).data ?? {}
        if (data.source !== undefined && data.target !== undefined) {
          const lines = requirements.get(`${data.source} ${data.target}`) ?? []
          return [`${escape(data.source)} → ${escape(data.target)}`, ...lines.map(mono)].join('<br>')
        }
        const node = byName.get(data.name ?? '')
        if (!node) return ''
        const lines = [`<b>${escape(label(node))}</b>`]
        if (node.license) lines.push(escape(node.license))
        if (node.reason) lines.push(escape(reasonText(node)))
        for (const item of node.constraints) lines.push(`${escape(item.parent)}: ${mono(item.specifier || '*')}`)
        for (const advisory of node.advisories) lines.push(escape(advisory.id))
        return lines.join('<br>')
      },
    },
    legend: { data: KINDS.map((item) => t(`project.dependencies.kinds.${item}`)), bottom: 0 },
    series: [series],
  }
})

const graphHeight = computed(() => `${Math.min(760, Math.max(360, (report.value?.nodes.length ?? 0) * 14)).toString()}px`)

const headers = computed(() => [
  { title: t('project.dependencies.columns.project'), key: 'name' },
  { title: t('project.dependencies.columns.source'), key: 'source' },
  { title: t('project.dependencies.columns.license'), key: 'license' },
  { title: t('project.dependencies.columns.requiredBy'), key: 'constraints', sortable: false },
  { title: t('project.dependencies.columns.depth'), key: 'depth', align: 'end' as const },
  { title: t('project.dependencies.columns.advisories'), key: 'advisories', sortable: false },
])

function advisoryUrl(id: string): string {
  return `https://osv.dev/vulnerability/${encodeURIComponent(id)}`
}
</script>

<template>
  <div>
    <div class="d-flex flex-wrap align-center ga-4 mb-4">
      <v-select
        v-model="python"
        :items="report?.pythons ?? []"
        :label="t('project.dependencies.python')"
        variant="outlined"
        density="compact"
        hide-details
        style="max-width: 140px"
        @update:model-value="retarget"
      />
      <v-btn-toggle v-model="platform" mandatory density="compact" variant="outlined" divided @update:model-value="retarget">
        <v-btn value="linux">Linux</v-btn>
        <v-btn value="macos">macOS</v-btn>
        <v-btn value="windows">Windows</v-btn>
      </v-btn-toggle>
      <v-chip-group v-if="report?.extras.length" v-model="extras" multiple column @update:model-value="retarget">
        <v-chip v-for="extra in report.extras" :key="extra" :value="extra" filter variant="outlined" size="small">[{{ extra }}]</v-chip>
      </v-chip-group>
      <v-spacer />
      <v-btn-toggle v-model="view" mandatory density="compact" variant="text">
        <v-btn value="graph">{{ t('project.dependencies.graph') }}</v-btn>
        <v-btn value="table">{{ t('project.dependencies.table') }}</v-btn>
      </v-btn-toggle>
    </div>
    <p v-if="report?.requires_python" class="text-caption text-medium-emphasis mb-2">
      {{ t('project.dependencies.requiresPython', { value: report.requires_python }) }}
    </p>

    <v-progress-linear v-if="loading" indeterminate class="mb-2" />
    <p v-if="loading && !report" class="text-medium-emphasis">{{ t('project.dependencies.resolving') }}</p>
    <v-alert v-if="error" type="error" variant="tonal" :text="error" class="mb-4" />

    <template v-if="report">
      <v-row dense class="mb-2">
        <v-col cols="6" md="3"><stat-tile :label="t('project.dependencies.total')" :value="String(dependencies.length)" :icon="mdiSourceBranch" /></v-col>
        <v-col cols="6" md="3"><stat-tile :label="t('project.dependencies.direct')" :value="String(direct)" :icon="mdiSourceBranch" /></v-col>
        <v-col cols="6" md="3"><stat-tile :label="t('project.dependencies.problems')" :value="String(problems.length)" :icon="mdiAlertCircle" /></v-col>
        <v-col cols="6" md="3"><stat-tile :label="t('project.dependencies.advisories')" :value="String(withAdvisories.length)" :icon="mdiShieldAlert" /></v-col>
      </v-row>

      <v-alert v-if="!report.complete" type="warning" variant="tonal" density="compact" class="mb-2" :text="t('project.dependencies.incomplete')" />
      <v-alert v-for="node in problems" :key="node.name" type="error" variant="tonal" density="compact" class="mb-2">
        <span class="mono">{{ node.name }}</span>: {{ reasonText(node) }}
        <span v-if="node.constraints.length" class="text-body-2">
          ({{ node.constraints.map((item) => `${item.parent} ${item.parent_version ?? ''} → ${item.specifier || '*'}`).join('; ') }})
        </span>
      </v-alert>
      <v-alert
        v-if="unknownRequirements.length"
        type="info"
        variant="tonal"
        density="compact"
        class="mb-2"
        :text="t('project.dependencies.unknownRequirements', { names: unknownRequirements.map(label).join(', ') })"
      />
      <p class="text-caption text-medium-emphasis mb-2">{{ t('project.dependencies.notCached', { n: notCached }) }}</p>

      <div v-if="licenseSpread.length" class="mb-3">
        <v-chip v-for="[license, count] in licenseSpread" :key="license" size="small" variant="tonal" class="mr-1 mb-1">{{ license }} · {{ count }}</v-chip>
      </div>

      <e-chart v-if="view === 'graph'" :option="graphOption" :label="t('project.dependencies.graphLabel')" :height="graphHeight" />

      <v-data-table
        v-else
        :headers="headers"
        :items="report.nodes"
        item-value="name"
        density="compact"
        :items-per-page="-1"
        hide-default-footer
        :sort-by="[{ key: 'depth', order: 'asc' }]"
      >
        <template #[`item.name`]="{ item }">
          <router-link
            v-if="item.source === 'local' || item.source === 'root'"
            class="mono"
            :to="{ name: 'project', params: { name: item.name, version: item.version ?? undefined }, query: { tab: 'dependencies' } }"
            >{{ label(item) }}</router-link
          >
          <span v-else class="mono">{{ label(item) }}</span>
          <span v-if="item.extras.length && item.source !== 'root'" class="mono text-medium-emphasis">[{{ item.extras.join(',') }}]</span>
          <v-chip v-if="item.yanked" size="x-small" color="warning" class="ml-1">{{ t('project.dependencies.yanked') }}</v-chip>
          <v-chip
            v-if="item.outdated"
            size="x-small"
            variant="outlined"
            class="ml-1"
            :title="t('project.dependencies.latest', { version: item.latest_version ?? '' })"
            >{{ t('project.dependencies.newer', { version: item.latest_version ?? '' }) }}</v-chip
          >
          <div v-if="item.summary" class="text-caption text-medium-emphasis">{{ item.summary }}</div>
        </template>
        <template #[`item.source`]="{ item }">
          <v-chip size="x-small" :color="kindColor[kind(item)]" variant="tonal">{{ t(`project.dependencies.kinds.${kind(item)}`) }}</v-chip>
          <div v-if="item.reason" class="text-caption text-error">{{ reasonText(item) }}</div>
          <div v-else-if="item.version && !item.requirements_known" class="text-caption text-medium-emphasis">
            {{ t('project.dependencies.requirementsUnknown') }}
          </div>
        </template>
        <template #[`item.license`]="{ value }">{{ value ?? '–' }}</template>
        <template #[`item.constraints`]="{ item }">
          <div v-for="constraint in item.constraints" :key="`${constraint.parent}-${constraint.requirement}`" class="text-body-2">
            <span class="mono">{{ constraint.parent }}</span>
            <span class="mono text-medium-emphasis"> {{ constraint.specifier || '*' }}</span>
          </div>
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
      </v-data-table>

      <template v-if="report.skipped.length">
        <div class="text-subtitle-2 mt-6 mb-1">{{ t('project.dependencies.skipped') }}</div>
        <p class="text-caption text-medium-emphasis mb-2">{{ t('project.dependencies.skippedHint') }}</p>
        <div v-for="item in report.skipped" :key="`${item.parent}-${item.requirement}`" class="text-body-2">
          <span class="mono">{{ item.parent }}</span> · <span class="mono text-medium-emphasis">{{ item.requirement }}</span>
        </div>
      </template>
    </template>
  </div>
</template>
