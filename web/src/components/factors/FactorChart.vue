<script setup lang="ts">
import { computed } from 'vue';
import { use } from 'echarts/core';
import { HeatmapChart, LineChart } from 'echarts/charts';
import { GridComponent, LegendComponent, TooltipComponent, VisualMapComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import VChart from 'vue-echarts';
import { resolvedTheme } from '@/composables/useTheme';
import type { Comparison, Value } from '@/api/factors';

use([HeatmapChart, LineChart, GridComponent, LegendComponent, TooltipComponent, VisualMapComponent, CanvasRenderer]);
const props = defineProps<{
  heading: string; labels: string[]; lines?: { name: string; data: Value[] }[]; matrix?: Comparison;
}>();
const option = computed(() => {
  const dark = resolvedTheme.value === 'dark';
  const color = dark ? '#cbd5e1' : '#475569';
  const common = { animation: false, textStyle: { color }, tooltip: { renderMode: 'richText', trigger: 'axis' } };
  if (props.matrix) {
    return {
      ...common, grid: { left: 110, right: 24, top: 14, bottom: 120 },
      xAxis: { type: 'category', data: props.labels, axisLabel: { rotate: 35, color, interval: 0 } },
      yAxis: { type: 'category', data: props.labels, axisLabel: { color, interval: 0 } },
      visualMap: { min: -1, max: 1, orient: 'horizontal', left: 'center', bottom: 0,
        textStyle: { color }, inRange: { color: ['#75a4ee', '#f1f5f9', '#f5a868'] } },
      tooltip: { trigger: 'item', renderMode: 'richText', formatter: ({ data }: { data: number[] }) =>
        `${props.labels[data[0]]} × ${props.labels[data[1]]}  ${data[2].toFixed(3)}` },
      series: [{ type: 'heatmap', label: { show: props.labels.length <= 8, color: '#172033',
        formatter: ({ data }: { data: number[] }) => data[2].toFixed(2) },
        data: props.matrix.matrix.flatMap((row, i) => row.flatMap((v, j) => v == null ? [] : [[j, i, v]])) }],
    };
  }
  return {
    ...common, color: ['#377edc', '#12a388', '#baa049', '#a080ce', '#e5794d'],
    legend: { top: 0, textStyle: { color }, type: 'scroll' },
    grid: { top: 38, bottom: 8, left: 4, right: 20, containLabel: true },
    xAxis: { type: 'category', data: props.labels, axisLabel: { color, hideOverlap: true } },
    yAxis: { type: 'value', axisLabel: { color }, splitLine: { lineStyle: { color: dark ? '#334155' : '#e2e8f0' } } },
    series: props.lines?.map(line => ({ ...line, type: 'line', symbolSize: 5, showSymbol: props.labels.length < 30 })),
  };
});
</script>
<template>
  <figure class="min-w-0 space-y-3">
    <figcaption class="text-sm font-medium">
      {{ heading }}
    </figcaption>
    <div class="overflow-x-auto">
      <div :style="matrix ? { minWidth: Math.max(520, labels.length * 75) + 'px', height: Math.max(400, labels.length * 55 + 140) + 'px' } : { height: '210px' }">
        <VChart
          :option="option"
          :update-options="{ notMerge: true }"
          autoresize
        />
      </div>
    </div>
  </figure>
</template>
