<script setup lang="ts">
// ECharts wrapper: registers only the chart types used, follows the Vuetify light/dark theme.
import { BarChart, GraphChart, LineChart, PieChart } from 'echarts/charts'
import { DatasetComponent, GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { use } from 'echarts/core'
import { SVGRenderer } from 'echarts/renderers'
import type { EChartsOption } from 'echarts'
import { computed } from 'vue'
import VChart from 'vue-echarts'
import { useTheme } from 'vuetify'

use([BarChart, GraphChart, LineChart, PieChart, DatasetComponent, GridComponent, LegendComponent, TooltipComponent, SVGRenderer])

const props = withDefaults(defineProps<{ option: EChartsOption; height?: string; label: string }>(), { height: '280px' })

const theme = useTheme()
const textColor = computed(() => (theme.current.value.dark ? 'rgba(255,255,255,0.75)' : 'rgba(0,0,0,0.7)'))
const lineColor = computed(() => (theme.current.value.dark ? 'rgba(255,255,255,0.15)' : 'rgba(0,0,0,0.12)'))
const palette = computed(() => {
  const colors = theme.current.value.colors
  return [colors.primary, colors.secondary, colors.success, colors.warning, colors.info, colors.error].map(String)
})

type Axis = Record<string, unknown> & { axisLabel?: Record<string, unknown> }

const themed = computed<EChartsOption>(() => {
  const option: Record<string, unknown> = {
    color: palette.value,
    backgroundColor: 'transparent',
    textStyle: { color: textColor.value, fontFamily: 'inherit' },
    ...props.option,
  }
  if (props.option.legend && !Array.isArray(props.option.legend)) {
    option.legend = { textStyle: { color: textColor.value }, ...props.option.legend }
  }
  // axis colours applied to whatever axes the option defines
  for (const name of ['xAxis', 'yAxis']) {
    const axis = option[name] as Axis | Axis[] | undefined
    if (axis) option[name] = Array.isArray(axis) ? axis.map(withAxisColors) : withAxisColors(axis)
  }
  return option
})

function withAxisColors(axis: Axis): Axis {
  return {
    axisLine: { lineStyle: { color: lineColor.value } },
    splitLine: { lineStyle: { color: lineColor.value } },
    ...axis,
    axisLabel: { color: textColor.value, ...axis.axisLabel },
  }
}
</script>

<template>
  <div role="img" :aria-label="label" :style="{ height }">
    <v-chart :option="themed" autoresize />
  </div>
</template>
