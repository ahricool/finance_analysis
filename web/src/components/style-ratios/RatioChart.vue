<script setup lang="ts">
import { computed, ref, watch, nextTick } from 'vue';
import { use } from 'echarts/core';
import { LineChart, ScatterChart } from 'echarts/charts';
import { LabelLayout } from 'echarts/features';
import {
  MarkAreaComponent,
  GridComponent,
  DataZoomComponent,
  LegendComponent,
  TooltipComponent,
} from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import VChart from 'vue-echarts';
import { resolvedTheme } from '@/composables/useTheme';
import { type ChartFocus, rangeStart, num, type Detail, type Performance, type Value } from '@/types/styleRatios';
import { ratioLabels } from '@/utils/styleRatioLabels';
import { ratioAnnotations } from '@/utils/styleRatioChart';
use([
  LabelLayout,
  MarkAreaComponent,
  LineChart,
  ScatterChart,
  GridComponent,
  DataZoomComponent,
  LegendComponent,
  TooltipComponent,
  CanvasRenderer,
]);
const props = defineProps<{
  data: Detail;
  performance?: Performance;
  range: string;
  mode: string;
  focus?: ChartFocus;
}>();
const emit = defineEmits<{ range: [string]; mode: [string] }>();
const chart = ref<InstanceType<typeof VChart>>();
const showTrades = ref(false);
const shade = ref(true);
const captions = computed(() => ratioLabels(props.data.legs, props.data.rule));
const annotations = computed(() => ratioAnnotations(props.data, showTrades.value));
const blue = '#3676d8',
  amber = '#d4862d';
const overlay = ref(false),
  ma = ref(false);
const periods = ['1y', '3y', '5y', '10y', 'all'];
const modes = [
  ['ratio', '比值'],
  ['legs', '双腿 · 100'],
  ['nav', '净值对照'],
];
// Preserve the selected trading dates when toggling overlays or resizing.
type Zoom = { start: number; end: number } | { startValue: number; endValue: number };
let zoom: Zoom | undefined;
const zoomCaption = ref('');
const dates = computed(() =>
  props.mode === 'nav' ? (props.performance?.days ?? []) : props.data.points.map((p) => p.day),
);
function onZoom(event: Zoom & { batch?: Zoom[] }) {
  const value = event.batch?.[0] || event;
  const days = dates.value;
  const last = days.length - 1;
  if ('start' in value) {
    zoom = { start: value.start, end: value.end };
    zoomCaption.value =
      days[Math.round((last * value.start) / 100)] + ' 至 ' + days[Math.round((last * value.end) / 100)];
  }
}
function clearZoom() {
  zoom = undefined;
  zoomCaption.value = '';
}
watch(() => [props.mode, props.range], clearZoom, { flush: 'sync' });
function presetWindow(range: string) {
  const days = dates.value;
  const cutoff = rangeStart(days.at(-1) || '', range);
  return {
    startValue: Math.max(
      0,
      days.findIndex((d) => d >= cutoff),
    ),
    endValue: Math.max(0, days.length - 1),
  };
}
function selectRange(range: string) {
  clearZoom();
  if (range === props.range)
    chart.value?.dispatchAction({ type: 'dataZoom', ...presetWindow(range) }, { silent: true });
  else emit('range', range);
}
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
  const days = dates.value;
  const title = captions.value;
  const series: Record<string, unknown>[] = [];
  const names: Array<string | { name: string; icon: string }> = [];
  const line = (name: string, values: Value[], style = 'solid', width = 1.7, extra: Record<string, unknown> = {}) => {
    names.push(name);
    series.push({
      type: 'line',
      name,
      data: values,
      showSymbol: false,
      connectNulls: false,
      lineStyle: { width, type: style },
      emphasis: { focus: 'series' },
      ...extra,
    });
  };
  if (mode === 'ratio') {
    const upperBlue = title.upperTargetsNumerator;
    const highColor = upperBlue ? blue : amber,
      lowColor = upperBlue ? amber : blue;
    const ratioColor = dark ? '#f39abb' : '#bc507e';
    function tag(label: string, color: string) {
      return {
        itemStyle: { color },
        endLabel: {
          show: true,
          color: '#fff',
          backgroundColor: color === ratioColor ? '#a63e6b' : color === amber ? '#a85a12' : color === blue ? '#265eb9' : color,
          formatter: ({ value }: { value: number }) => (value == null ? '' : label + ' ' + num(value)),
          fontSize: 10,
          padding: [4, 4],
          borderRadius: 3,
          distance: 4,
        },
        labelLayout: { moveOverlap: 'shiftY' },
      };
    }
    const bands = (data.periods ?? []).map((p) => [
      {
        xAxis: p.start,
        itemStyle: { color: p.side === 'A' ? blue : p.side === 'B' ? amber : '#94a3b8', opacity: dark ? 0.16 : 0.095 },
      },
      { xAxis: p.end },
    ]);
    line(
      title.a + ' / ' + title.b,
      rows.map((p) => p.ratio),
      'solid',
      2.2,
      {
        ...tag('比值', ratioColor),
        markArea: shade.value ? { silent: true, data: bands } : undefined,
      },
    );
    line(
      title.upper,
      rows.map((p) => p.upper),
      'dashed',
      1.6,
      tag('上轨', highColor),
    );
    line(
      title.lower,
      rows.map((p) => p.lower),
      'dashed',
      1.6,
      tag('下轨', lowColor),
    );
    if (data.rule === 'staged')
      line(
        '停投线',
        rows.map(() => data.config.stop),
        'dashed',
        1.6,
        tag('停投', '#8758b2'),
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
    for (const { color, ...marker } of annotations.value.markers) {
      names.push(marker.symbolRotate === 180 ? { name: marker.name, icon: 'path://M0 0L12 0L6 10Z' } : marker.name);
      series.push({
        ...marker,
        type: 'scatter',
        z: 6,
        itemStyle:
          marker.symbol === 'emptyCircle'
            ? { opacity: 1, color, borderWidth: 2, borderColor: color }
            : { opacity: 1, color, borderWidth: 1, borderColor: dark ? '#1e293b' : '#fff' },
      });
    }
  } else if (mode === 'legs') {
    line(
      title.a,
      rows.map((p) => p.normA),
    );
    line(
      title.b,
      rows.map((p) => p.normB),
    );
  } else for (const m of performance?.rows || []) line(title.plans[m.rule], m.curve);
  function tooltip(items: Array<{ axisValue: string }>) {
    const day = items[0]?.axisValue;
    if (!day) return '';
    if (mode === 'nav') {
      const i = days.indexOf(day);
      return [day, ...(performance?.rows || []).map((m) => title.plans[m.rule] + '  ' + num(m.curve[i]))].join('\n');
    }
    return annotations.value.tooltip(day);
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
    grid: { top: 50, bottom: 72, left: 12, right: mode === 'ratio' ? 91 : 20, containLabel: true },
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
      backgroundColor: dark ? '#172235' : '#ffffff',
      borderColor: grid,
      textStyle: { fontSize: 11, color: text, lineHeight: 17 },
      padding: 7,
    },
    dataZoom: ['inside', 'slider'].map((type) => ({
      type,
      ...(zoom || presetWindow(range)),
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
  async (target) => {
    if (!target) return;
    await nextTick();
    const index = props.data.points.findIndex((p) => p.day === target.start);
    const end = target.end ? props.data.points.findIndex((p) => p.day === target.end) : index;
    const padding = target.end ? Math.max(2, Math.ceil((end - index) * 0.04)) : 45;
    if (index < 0 || end < index) return;
    zoom = {
      startValue: Math.max(0, index - padding),
      endValue: Math.min(end + padding, props.data.points.length - 1),
    };
    zoomCaption.value = target.end ? '持仓区间 ' + target.start + ' 至 ' + target.end : '信号日 ' + target.start;
    chart.value?.dispatchAction({ type: 'dataZoom', ...zoom }, { silent: true });
    if (!target.end) chart.value?.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: index });
  },
);
</script>
<template>
  <section
    data-ratio-chart
    class="flex min-w-0 flex-col scroll-mt-20 rounded-xl border bg-card px-3 py-4 sm:px-5"
  >
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="min-w-0 break-all text-base font-semibold">
        {{ data.config.name }}
      </h2>
      <div class="flex gap-1 text-xs">
        <button
          v-for="v in periods"
          :key="v"
          class="rounded-md px-2 py-1.5 hover:bg-muted"
          :class="!zoomCaption && range === v ? 'bg-brand/10 font-semibold text-brand' : 'text-muted-foreground'"
          :aria-pressed="!zoomCaption && range === v"
          @click="selectRange(v)"
        >
          {{ v === 'all' ? '全部' : parseInt(v) + '年' }}
        </button>
      </div>
    </div>
    <div
      v-if="zoomCaption"
      role="status"
      class="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground"
    >
      {{ zoomCaption }}<button
        class="text-brand"
        @click="selectRange(range)"
      >
        恢复区间
      </button>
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
      class="mt-2 grow"
      style="height: 0; min-height: clamp(320px, 42vh, 480px)"
      :option="option"
      :update-options="{ notMerge: true }"
      autoresize
      @datazoom="onZoom"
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
    <div
      v-if="mode === 'ratio'"
      class="mb-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground"
    >
      <label class="flex items-center gap-1.5"><input
        v-model="shade"
        type="checkbox"
      />持仓底色</label>
      <template v-if="shade">
        <span
          v-for="(value, i) in [captions.a, captions.b, data.rule === 'staged' ? '初始现金' : '初始各半']"
          :key="i"
          class="inline-flex min-w-0 items-center gap-1.5 break-all"
        >
          <span
            class="size-2.5 shrink-0 rounded-sm opacity-70"
            :style="{ backgroundColor: [blue, amber, '#94a3b8'][i] }"
          />{{ value }}
        </span>
      </template>
      <span
        v-if="data.events.length"
        class="leading-relaxed"
      >
        三角形标记确认日，下一交易日收盘模拟成交。<template v-if="data.rule === 'staged'">菱形表示停投或减半。</template><template v-if="annotations.markers.some((m) => m.symbol === 'emptyCircle')">空心圆表示未执行。</template>
      </span>
    </div>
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
          v-model="showTrades"
          type="checkbox"
        /> 模拟成交点</label>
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
