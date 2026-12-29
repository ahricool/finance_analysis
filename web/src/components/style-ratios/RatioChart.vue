<script setup lang="ts">
import { computed, ref, watch, nextTick } from 'vue';
import { use } from 'echarts/core';
import { LineChart, ScatterChart } from 'echarts/charts';
import { GridComponent, DataZoomComponent, LegendComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import VChart from 'vue-echarts';
import { resolvedTheme } from '@/composables/useTheme';
import {
  labels,
  rangeStart,
  actions,
  identity,
  num,
  pct,
  weights,
  type Detail,
  type Performance,
  type Point,
  type Value,
} from '@/types/styleRatios';
use([LineChart, ScatterChart, GridComponent, DataZoomComponent, LegendComponent, TooltipComponent, CanvasRenderer]);
const props = defineProps<{ data: Detail; performance?: Performance; range: string; mode: string; focus: string }>();
const emit = defineEmits<{ range: [string]; mode: [string] }>();
const chart = ref<InstanceType<typeof VChart>>();
const overlay = ref(false),
  ma = ref(false);
const periods = ['1y', '3y', '5y', '10y', 'all'];
const modes = [
  ['ratio', '比值'],
  ['legs', '双腿 · 100'],
  ['nav', '净值对照'],
];
const option = computed(() => {
  const { data, performance, mode, range } = props;
  const dark = resolvedTheme.value === 'dark';
  const text = dark ? '#bac6d6' : '#59677a',
    grid = dark ? '#303645' : '#e6eaf0';
  const colors = [
    dark ? '#8cbcff' : '#245dc1',
    '#dc8933',
    dark ? '#4dd3b7' : '#098570',
    '#9876d9',
    '#ca5d92',
    '#8596a9',
    '#518b35',
    '#d0544a',
  ];
  const rows = data.points;
  const days = mode === 'nav' ? performance?.days || [] : rows.map((p) => p.day);
  const last = days.at(-1) || '';
  const first =
    range === 'all'
      ? 0
      : Math.max(
          0,
          days.findIndex((d) => d >= rangeStart(last, range)),
        );
  const series: Record<string, unknown>[] = [];
  const names: string[] = [];
  const line = (name: string, values: Value[], style = 'solid', width = 1.7) => {
    names.push(name);
    series.push({
      type: 'line',
      name,
      data: values,
      showSymbol: false,
      connectNulls: false,
      lineStyle: { width, type: style },
      emphasis: { focus: 'series' },
    });
  };
  const events = new Map<string, string[]>();
  const add = (d: string, n: string) => events.set(d, [...(events.get(d) || []), n]);
  if (mode === 'ratio') {
    line(
      '归一化比值',
      rows.map((p) => p.ratio),
      'solid',
      2.3,
    );
    line(
      '上轨',
      rows.map((p) => p.upper),
      'dashed',
    );
    line(
      '下轨',
      rows.map((p) => p.lower),
      'dashed',
    );
    if (data.rule === 'staged')
      line(
        '停投',
        rows.map(() => data.config.stop),
        'dashed',
      );
    if (overlay.value)
      for (const k of ['p20', 'p50', 'p80'] as const)
        line(
          k.toUpperCase(),
          rows.map((p) => p[k]),
          'dotted',
        );
    if (ma.value)
      for (const k of ['ma20', 'ma60', 'ma120', 'ma250'] as const)
        line(
          k.toUpperCase(),
          rows.map((p) => p[k]),
          'dotted',
        );
    const markers = new Map<string, Array<[string, number]>>();
    const mark = (name: string, d: string, v: number) => {
      if (!markers.has(name)) markers.set(name, []);
      markers.get(name)?.push([d, v]);
    };
    const levels = new Map(rows.map((p) => [p.day, p.ratio]));
    for (const e of data.events) {
      add(e.day, '信号 · ' + actions[e.action] + ' · ' + e.status);
      const name = e.action === 'start' ? 'A' : e.action === 'stop' ? '停投' : e.action === 'half' ? '减半' : e.action;
      mark(e.status.startsWith('未执行') ? '未执行' : '信号 ' + name, e.day, e.ratio);
      if (e.executed) {
        add(e.executed, '模拟执行 · ' + actions[e.action]);
        mark('执行', e.executed, levels.get(e.executed) ?? e.ratio);
      }
    }
    for (const [name, points] of markers) {
      names.push(name);
      series.push({
        name,
        type: 'scatter',
        symbol:
          name === '执行'
            ? 'circle'
            : name === '未执行'
              ? 'rect'
              : name.endsWith('A') || name.endsWith('B')
                ? 'triangle'
                : 'diamond',
        symbolRotate: name.endsWith('B') ? 180 : 0,
        symbolSize: name === '执行' ? 7 : 11,
        data: points,
        z: 6,
        itemStyle: {
          opacity: 1,
          color:
            name === '执行' ? colors[0] : name.endsWith('A') ? '#df4657' : name.endsWith('B') ? '#0b9b7a' : '#b77928',
        },
      });
    }
  } else if (mode === 'legs') {
    line(
      'A',
      rows.map((p) => p.normA),
    );
    line(
      'B',
      rows.map((p) => p.normB),
    );
  } else for (const m of performance?.rows || []) line(labels[m.rule], m.curve);
  function tooltip(items: Array<{ axisValue: string }>) {
    const day = items[0]?.axisValue;
    const i = days.indexOf(day);
    if (i < 0) return '';
    if (mode === 'nav')
      return [day, ...(performance?.rows || []).map((m) => labels[m.rule] + '  ' + num(m.curve[i]))].join('\n');
    const p: Point = rows[i];
    return [
      day,
      ...data.legs.map((l, j) => identity(l) + '  ' + num(j ? p.b : p.a)),
      '比值 ' + num(p.ratio, 6) + '   1 年位置 ' + pct(p.rank1),
      '下轨 ' + num(p.lower) + '   上轨 ' + num(p.upper),
      ...(data.rule === 'staged' ? ['停投线 ' + num(data.config.stop)] : []),
      weights(p.weights),
      ...(events.get(day) || []),
    ].join('\n');
  }
  return {
    animation: false,
    color: colors,
    legend: {
      type: 'scroll',
      data: names,
      top: 4,
      textStyle: { color: text, fontSize: 11 },
      pageTextStyle: { color: text },
    },
    grid: { top: 50, bottom: 72, left: 12, right: 20, containLabel: true },
    xAxis: {
      type: 'category',
      data: days,
      boundaryGap: false,
      axisLabel: { color: text, hideOverlap: true, showMaxLabel: false },
      axisLine: { lineStyle: { color: grid } },
    },
    yAxis: {
      type: 'value',
      scale: true,
      splitNumber: 5,
      axisLabel: { color: text },
      splitLine: { lineStyle: { color: grid } },
    },
    tooltip: {
      trigger: 'axis',
      confine: true,
      renderMode: 'richText',
      formatter: tooltip,
      axisPointer: { type: 'cross' },
      textStyle: { fontSize: 11 },
    },
    dataZoom: ['inside', 'slider'].map((type) => ({
      type,
      startValue: first,
      endValue: Math.max(0, days.length - 1),
      bottom: 10,
      height: 24,
      showDetail: false,
      filterMode: 'filter',
      borderColor: grid,
    })),
    series,
  };
});
watch(
  () => props.focus,
  async (day) => {
    if (!day) return;
    await nextTick();
    const index = props.data.points.findIndex((p) => p.day === day);
    if (index < 0) return;
    chart.value?.dispatchAction({
      type: 'dataZoom',
      startValue: Math.max(0, index - 45),
      endValue: Math.min(index + 45, props.data.points.length - 1),
    });
    chart.value?.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: index });
  },
);
</script>
<template>
  <section class="min-w-0 rounded-xl border bg-card px-3 py-4 sm:px-5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="text-base font-semibold">
        {{ data.config.name }}
      </h2>
      <div class="flex gap-1 text-xs">
        <button
          v-for="v in periods"
          :key="v"
          class="rounded-md px-2 py-1.5 hover:bg-muted"
          :class="range === v ? 'bg-brand/10 font-semibold text-brand' : 'text-muted-foreground'"
          :aria-pressed="range === v"
          @click="emit('range', v)"
        >
          {{ v === 'all' ? '全部' : parseInt(v) + '年' }}
        </button>
      </div>
    </div>
    <div
      v-if="mode === 'nav' && !performance?.days.length"
      class="grid h-80 place-content-center text-muted-foreground"
    >
      {{ performance?.reason || '正在计算净值…' }}
    </div>
    <VChart
      v-else-if="data.points.length"
      ref="chart"
      class="mt-2"
      style="height: clamp(310px, 42vh, 480px)"
      :option="option"
      :update-options="{ notMerge: true }"
      autoresize
    />
    <p
      v-else
      class="grid h-72 place-content-center text-muted-foreground"
    >
      尚无共同有效日线
    </p>
    <p
      v-if="mode === 'nav' && performance?.reason"
      class="pb-2 text-xs text-destructive"
    >
      {{ performance.reason }}
    </p>
    <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
      <div class="flex rounded-lg bg-muted p-1">
        <button
          v-for="[key, label] in modes"
          :key="key"
          :aria-pressed="mode === key"
          class="rounded-md px-2 py-1.5"
          :class="mode === key ? 'bg-card shadow-sm' : 'text-muted-foreground'"
          @click="emit('mode', key)"
        >
          {{ label }}
        </button>
      </div>
      <template v-if="mode === 'ratio'">
        <label><input
          v-model="overlay"
          type="checkbox"
        /> 分位带</label><label><input
          v-model="ma"
          type="checkbox"
        /> 均线</label>
      </template>
    </div>
  </section>
</template>
