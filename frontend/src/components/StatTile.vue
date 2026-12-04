<script setup lang="ts">
import { mdiTrendingDown, mdiTrendingNeutral, mdiTrendingUp } from '@mdi/js'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

/**
 * A key figure: icon chip, label, monospace value, optional trend against the previous period and a sparkline.
 * The sparkline is plain SVG, so a dashboard of tiles needs no chart library.
 */
const props = defineProps<{
  label: string
  value: string
  icon?: string
  /** relative change in percent against the previous period; null hides the trend */
  trend?: number | null
  /** caption under the value when there is no trend */
  hint?: string
  spark?: number[]
}>()

const { t } = useI18n()

const trendIcon = computed(() => {
  if (props.trend === undefined || props.trend === null) return null
  return props.trend > 0 ? mdiTrendingUp : props.trend < 0 ? mdiTrendingDown : mdiTrendingNeutral
})
const trendColor = computed(() => (props.trend && props.trend > 0 ? 'success' : props.trend && props.trend < 0 ? 'error' : 'medium-emphasis'))

const WIDTH = 120
const HEIGHT = 32
const sparkPath = computed(() => {
  const values = props.spark ?? []
  if (values.length < 2) return null
  const max = Math.max(...values, 1)
  const step = WIDTH / (values.length - 1)
  const points = values.map((value, index) => [index * step, HEIGHT - 2 - (value / max) * (HEIGHT - 4)] as const)
  const line = points.map(([x, y], index) => `${index ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`).join(' ')
  return { line, area: `${line} L${String(WIDTH)},${String(HEIGHT)} L0,${String(HEIGHT)} Z` }
})
</script>

<template>
  <v-card class="stat-tile h-100">
    <v-card-text class="pa-4">
      <div class="d-flex align-center ga-3 mb-3">
        <div v-if="icon" class="stat-tile__icon"><v-icon :icon="icon" size="18" /></div>
        <div class="text-body-2 text-medium-emphasis">{{ label }}</div>
      </div>
      <div class="d-flex align-end justify-space-between ga-2">
        <div>
          <div class="mono stat-tile__value">{{ value }}</div>
          <div v-if="trendIcon" class="d-flex align-center ga-1 text-caption mt-1" :class="`text-${trendColor}`">
            <v-icon :icon="trendIcon" size="16" />
            <span class="mono">{{ trend! > 0 ? '+' : '' }}{{ Math.round(trend!) }}%</span>
            <span class="text-medium-emphasis">{{ t('dashboard.vsPrevious') }}</span>
          </div>
          <div v-else-if="hint" class="text-caption text-medium-emphasis mt-1">{{ hint }}</div>
        </div>
        <svg v-if="sparkPath" class="stat-tile__spark" :viewBox="`0 0 ${WIDTH} ${HEIGHT}`" preserveAspectRatio="none" aria-hidden="true">
          <path :d="sparkPath.area" class="stat-tile__spark-area" />
          <path :d="sparkPath.line" class="stat-tile__spark-line" />
        </svg>
      </div>
    </v-card-text>
  </v-card>
</template>

<style scoped>
.stat-tile__icon {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  display: grid;
  place-items: center;
  color: rgb(var(--v-theme-primary));
  background: rgba(var(--v-theme-primary), 0.12);
}
.stat-tile__value {
  font-size: 1.65rem;
  font-weight: 600;
  line-height: 1.1;
  letter-spacing: -0.02em;
}
.stat-tile__spark {
  width: 120px;
  height: 32px;
  flex: none;
}
.stat-tile__spark-line {
  fill: none;
  stroke: rgb(var(--v-theme-primary));
  stroke-width: 1.5;
  vector-effect: non-scaling-stroke;
}
.stat-tile__spark-area {
  fill: rgba(var(--v-theme-primary), 0.12);
}
</style>
