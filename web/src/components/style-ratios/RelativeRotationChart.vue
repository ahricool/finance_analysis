<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { use } from 'echarts/core';
import { useElementSize } from '@vueuse/core';
import { LinesChart, ScatterChart } from 'echarts/charts';
import { GridComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import VChart from 'vue-echarts';
import { resolvedTheme } from '@/composables/useTheme';
import { identity, num, pct } from '@/types/styleRatios';
import type { Rotation, RotationAsset, Zone } from '@/types/styleRotation';
import { extent, trail, zoneName } from '@/utils/styleRotation';

use([LinesChart, ScatterChart, GridComponent, TooltipComponent, CanvasRenderer]);
const props = defineProps<{
  data: Rotation;
  assets: RotationAsset[];
  index: number;
  focus?: RotationAsset;
  tail: number;
  playing: boolean;
}>();
const emit = defineEmits<{ select: [code: string] }>();
const fit = ref(false),
  anchor = ref(props.index);
watch(
  () => props.playing,
  (running) => {
    if (running) anchor.value = props.index;
  },
);
function adapt() {
  fit.value = !fit.value;
  anchor.value = props.index;
}
const symbols: Record<Zone, string> = {
  leading: 'circle',
  improving: 'diamond',
  lagging: 'rect',
  weakening: 'roundRect',
  boundary: 'triangle',
};
const colors: Record<Zone, string> = {
  leading: '#177e70',
  improving: '#3268bc',
  lagging: '#b34b6f',
  weakening: '#a86518',
  boundary: '#64748b',
};
const plot = ref<HTMLElement>();
const { width, height } = useElementSize(plot);
const radii = computed(() => {
  const { assets, index, playing, tail } = props;
  return extent(assets, (playing ? Math.min(index, anchor.value) : index) - tail + 1, index, fit.value);
});
// Offer a touch-sized alternative for every marker intersecting the selected one.
const nearby = computed(() => {
  const { focus, index: i } = props;
  if (!focus?.zone[i]) return [];
  const [rx, ry] = radii.value;
  return props.assets.filter((a) => {
    if (focus === a || !a.zone[i]) return false;
    const dx = ((a.x[i]! - focus.x[i]!) * width.value) / (2 * rx);
    const dy = ((a.y[i]! - focus.y[i]!) * height.value) / (2 * ry);
    return Math.hypot(dx, dy) < 28;
  });
});
const option = computed(() => {
  const { assets, data, index: i, tail, focus } = props;
  const dark = resolvedTheme.value === 'dark';
  const ink = dark ? '#d1d9e6' : '#475569';
  const [rx, ry] = radii.value;
  const axis = (r: number) => ({
    type: 'value',
    min: 100 - r,
    max: 100 + r,
    interval: r / 2,
    axisLine: { show: false },
    axisTick: { show: false },
    axisLabel: { color: ink, fontSize: 10, formatter: (v: number) => String(+v.toFixed(2)) },
    splitLine: { lineStyle: { color: dark ? '#ffffff18' : '#64748b24' } },
  });
  const segments = [],
    points = [];
  for (const a of assets) {
    const zone = a.zone[i];
    if (!zone) continue;
    const code = a.leg.code,
      selected = focus === a,
      opacity = focus && !selected ? 0.32 : 1;
    const coords = trail(a, i, tail);
    const color = colors[zone];
    for (let j = 1; j < coords.length; j++) {
      segments.push({
        coords: coords.slice(j - 1, j + 1),
        lineStyle: { color, opacity: opacity * (0.14 + (0.85 * j) / coords.length), width: selected ? 3 : 1.6 },
      });
    }
    // Arrow at the last segment midpoint, so it remains separate from the numbered endpoint.
    const end = coords.at(-1)!;
    const before = coords
      .slice(0, -1)
      .reverse()
      .find((v) => v[0] !== end[0] || v[1] !== end[1]);
    if (before)
      segments.push({
        coords: [before, before.map((v, k) => (v + end[k]) / 2)],
        symbol: ['none', 'arrow'],
        symbolSize: selected ? 10 : 7,
        lineStyle: { color, opacity, width: 0 },
      });
    points.push({
      name: identity(a.leg),
      code,
      value: end,
      symbol: symbols[zone],
      symbolSize: (zone === 'improving' ? 30 : 22) + (selected ? 6 : 0),
      itemStyle: {
        color,
        opacity,
        borderColor: selected ? '#f45b95' : dark ? '#20232b' : '#fff',
        borderWidth: selected ? 3 : 1,
      },
      label: {
        show: true,
        formatter: String(data.assets.indexOf(a) + 1),
        color: '#fff',
        fontSize: 11,
        fontWeight: 600,
      },
      tooltip: {
        formatter: () =>
          [
            identity(a.leg),
            '基准 ' + identity(data.meta.benchmark),
            data.sessions[i] + ' · ' + zoneName(zone),
            'X ' + num(a.x[i]) + '   Y ' + num(a.y[i]),
            '20 日超额 ' + pct(a.excess[i], ' 个百分点'),
          ].join('\n'),
      },
    });
  }
  return {
    animation: false,
    grid: { left: 43, right: 24, top: 26, bottom: 35, containLabel: false },
    xAxis: axis(rx),
    yAxis: axis(ry),
    tooltip: {
      trigger: 'item',
      renderMode: 'richText',
      confine: true,
      textStyle: { fontSize: 11 },
      backgroundColor: dark ? '#202732' : '#fff',
    },
    series: [
      { type: 'lines', coordinateSystem: 'cartesian2d', silent: true, data: segments, z: 2 },
      {
        type: 'scatter',
        data: points.sort((a, b) => Number(a.code === focus?.leg.code) - Number(b.code === focus?.leg.code)),
        z: 4,
      },
    ],
  };
});
function select(event: unknown) {
  const code = (event as { data?: { code?: string } }).data?.code;
  if (code) emit('select', code);
}
</script>
<template>
  <div
    class="relative"
    data-testid="rrg-chart"
    :aria-label="'相对强度 X 与动量 Y · 基准 ' + identity(data.meta.benchmark)"
  >
    <div class="relative h-[340px] sm:h-[405px]">
      <div
        ref="plot"
        class="absolute inset-[26px_24px_35px_43px] grid grid-cols-2 grid-rows-2 text-xs font-medium"
      >
        <div class="bg-blue-500/7 p-2 text-blue-700 dark:text-blue-300">
          ◇ 改善
        </div>
        <div class="bg-teal-500/8 p-2 text-right text-teal-700 dark:text-teal-300">
          ● 领先
        </div>
        <div class="flex items-end bg-rose-500/7 p-2 text-rose-700 dark:text-rose-300">
          ■ 落后
        </div>
        <div class="flex items-end justify-end bg-amber-500/9 p-2 text-amber-700 dark:text-amber-300">
          ▢ 转弱
        </div>
        <div class="absolute left-1/2 h-full border-l border-foreground/45" />
        <div class="absolute top-1/2 w-full border-t border-foreground/45" />
      </div>
      <VChart
        class="relative"
        :option="option"
        :update-options="{ notMerge: true }"
        autoresize
        @click="select"
      />
      <span class="absolute left-2 top-0 text-[11px] text-muted-foreground">Y 动量 ↑</span>
      <button
        class="absolute right-1 top-0 text-xs text-brand"
        @click="adapt"
      >
        {{ fit ? '默认比例' : '适配坐标' }}
      </button>
      <span class="absolute bottom-0 right-3 text-[11px] text-muted-foreground">X 强度 →</span>
      <p
        v-if="!assets.some((a) => a.zone[index])"
        class="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 rounded-md border bg-card p-2 text-center text-xs"
      >
        {{ assets.length ? '当日无完整点 · 详见象限明细' : '暂无选中标的' }}
      </p>
    </div>
    <div
      v-if="nearby.length"
      class="mt-2 flex flex-wrap gap-2 text-xs text-muted-foreground"
    >
      邻近点
      <button
        v-for="a in nearby"
        :key="a.leg.code"
        class="text-left underline"
        @click="emit('select', a.leg.code)"
      >
        {{ data.assets.indexOf(a) + 1 }} · {{ identity(a.leg) }}
      </button>
    </div>
  </div>
</template>
