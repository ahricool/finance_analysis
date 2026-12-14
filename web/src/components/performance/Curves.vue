<script setup lang="ts">
import { computed, ref } from 'vue';
import { use } from 'echarts/core';
import { LineChart } from 'echarts/charts';
import { DataZoomComponent, GridComponent, LegendComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import VChart from 'vue-echarts';
import { Button } from '@/components/ui/button';
import { useTheme } from '@/composables/useTheme';
import type { Series } from '@/api/performance';
import { formatDate, formatDateTime, getDisplayTimezone } from '@/utils/format';
import { label, num, pct } from './display';

use([LineChart, CanvasRenderer, GridComponent, TooltipComponent, LegendComponent, DataZoomComponent]);
const props = defineProps<{ reports: Series[]; selected: Series; currency: string }>();
const { resolvedTheme } = useTheme();
const absolute = ref(false);
const options = computed(() => {
  const isDark = resolvedTheme.value === 'dark';
  const muted = isDark ? '#a9afbd' : '#667085';
  const split = isDark ? '#ffffff1a' : '#0f172a14';
  const amount = absolute.value || !props.selected.base;
  const charts = props.selected.base ? [0, 1] : [0];
  const names = props.reports.map((s,i) => (i + 1) + ' · ' + label(s));
  const colors = ['#de7293','#5182cd','#c28b37','#349885','#9868ce','#6b9c32'];
  const zone = getDisplayTimezone();
  return {
    useUTC: true, animation: false,
    legend: { type: 'scroll', data: names, top: 0, textStyle: { color: muted } },
    grid: charts.map(i => ({ left: 80, right: 26, top: i ? '69%' : 54, height: i ? '17%' : charts.length === 1 ? '70%' : '42%' })),
    tooltip: { trigger: 'axis', renderMode: 'richText', confine: true },
    xAxis: charts.map(i => ({
      gridIndex: i, type: 'time', axisLabel: { color: muted, hideOverlap: true, formatter: (x: number) => formatDate(new Date(x).toISOString()) },
      axisPointer: { label: { formatter: (e: {value:number}) => formatDateTime(new Date(e.value).toISOString()) + ' ' + zone } },
    })),
    yAxis: charts.map(i => ({
      gridIndex: i, type: 'value', scale: true, name: i ? '回撤' : amount ? props.currency : '净值',
      nameTextStyle: { color: muted }, axisLabel: { color: muted, formatter: (v: number) => i ? pct(v) : num(v, 3) },
      splitLine: { lineStyle: { color: split } },
    })),
    dataZoom: [{ type: 'inside', xAxisIndex: charts }, { type: 'slider', xAxisIndex: charts, bottom: 4, height: 17, showDetail: false }],
    series: props.reports.flatMap((s,index) => charts.map(i => ({
      type: 'line', name: names[index], step: 'end', showSymbol: false,
      itemStyle: { color: colors[index % colors.length] },
      lineStyle: { width: props.selected === s ? 2.5 : 1.5, opacity: props.selected === s ? 1 : .72 },
      xAxisIndex: i, yAxisIndex: i,
      data: s.curve.map(p => [Date.parse(p.time), i ? p.drawdown : amount ? p.pnl : p.nav]),
      tooltip: { valueFormatter: (v: number) => i ? pct(v) : num(v, 4) },
    }))),
  };
});
</script>

<template>
  <div class="flex flex-wrap items-center justify-between gap-2">
    <h2 class="font-semibold">
      {{ selected.base ? '收益与回撤' : '每股累计盈亏' }}
    </h2>
    <div
      v-if="selected.base"
      class="flex gap-1"
    >
      <Button
        v-for="item in [false,true]"
        :key="String(item)"
        size="sm"
        :variant="absolute === item ? 'secondary' : 'ghost'"
        :aria-pressed="item === absolute"
        @click="absolute = item"
      >
        {{ item ? '累计收益' : '归一化净值' }}
      </Button>
    </div>
  </div>
  <div
    class="mt-3 h-[390px] w-full"
    data-testid="realized-chart"
  >
    <VChart
      class="h-full w-full"
      :option="options"
      :update-options="{notMerge:true}"
      autoresize
      aria-label="已平仓策略收益与回撤对比"
    />
  </div>
</template>
