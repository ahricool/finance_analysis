<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { use } from 'echarts/core';
import { LineChart } from 'echarts/charts';
import { GridComponent, MarkLineComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import VChart from 'vue-echarts';
import BilingualLabel from '@/components/app/BilingualLabel.vue';
import { resolvedTheme } from '@/composables/useTheme';
import { windows, type Rotation, type HistoryWindow } from '@/types/styleRotation';
import { identity, num, pct, tone } from '@/types/styleRatios';
import { scoreText, signed, type ComponentRow } from '@/utils/styleRotation';
use([LineChart, GridComponent, MarkLineComponent, CanvasRenderer]);
const props = defineProps<{ data: Rotation; index: number; rows: ComponentRow[]; active?: string }>();
const emit = defineEmits<{ period: [key: HistoryWindow]; lock: [i: number]; pick: [key: string] }>();
const preview = ref<number>(),
  change = ref(false);
const cursor = computed(() => preview.value ?? props.index);
watch(
  () => props.index,
  () => {
    preview.value = undefined;
  },
);
const days = computed(() => props.data.sessions.slice(props.data.meta.offset));
const option = computed(() => {
  const dark = resolvedTheme.value === 'dark',
    ink = dark ? '#bac4d4' : '#64748b';
  return {
    animation: false,
    grid: { left: 30, right: 12, top: 12, bottom: 26 },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: days.value,
      axisTick: { show: false },
      axisLabel: { fontSize: 10, color: ink, hideOverlap: true, formatter: (v: string) => v.slice(2, 7) },
    },
    yAxis: {
      type: 'value',
      min: 0,
      max: 100,
      interval: 20,
      axisLabel: { fontSize: 10, color: ink },
      splitLine: { lineStyle: { color: dark ? '#ffffff1a' : '#64748b33' } },
    },
    series: [
      {
        type: 'line',
        data: props.data.risk.score.slice(props.data.meta.offset),
        connectNulls: false,
        showSymbol: true,
        symbol: 'circle',
        symbolSize: 2,
        lineStyle: { width: 1.7 },
        color: dark ? '#86b4ff' : '#366bc3',
        markLine: {
          silent: true,
          symbol: 'none',
          label: { show: false },
          lineStyle: { color: ink, type: 'dashed' },
          data: [{ yAxis: 50 }],
        },
      },
    ],
  };
});
const benchmark = computed(() => ({
  animation: false,
  grid: { left: 30, right: 12, top: 8, bottom: 8 },
  xAxis: { ...option.value.xAxis, show: false },
  yAxis: {
    type: 'value',
    scale: true,
    splitNumber: 2,
    axisLabel: { ...option.value.yAxis.axisLabel, fontSize: 9 },
    splitLine: option.value.yAxis.splitLine,
  },
  series: [
    {
      type: 'line',
      data: props.data.risk.benchmarkIndex.slice(props.data.meta.offset),
      showSymbol: false,
      color: '#d4862d',
      lineStyle: { width: 1.5 },
    },
  ],
}));
const marker = computed(() =>
  days.value.length === 1 ? '50%' : ((cursor.value - props.data.meta.offset) / (days.value.length - 1)) * 100 + '%',
);
function toIndex(e: MouseEvent) {
  const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
  const pos = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
  return props.data.meta.offset + Math.round(pos * (days.value.length - 1));
}
const metric = computed(() => (change.value ? 'delta5' : 'contribution'));
const ranks = computed(() =>
  [1, -1].map((sign) =>
    props.rows
      .filter((r) => (r[metric.value] ?? 0) * sign > 0)
      .sort((a, b) => sign * (b[metric.value]! - a[metric.value]!))
      .slice(0, 2),
  ),
);
</script>
<template>
  <section class="min-w-0 rounded-xl border bg-card p-4">
    <BilingualLabel
      label="riskAppetite"
      class="font-semibold"
    />
    <p class="mt-1 text-xs text-muted-foreground">
      双腿比值的综合评分 · 0–100 分
    </p>
    <div class="mt-3 flex flex-wrap gap-1">
      <button
        v-for="(name, key) in windows"
        :key="key"
        :aria-pressed="data.meta.window === key"
        class="rounded-md px-2 py-1 text-xs aria-pressed:bg-brand/10 aria-pressed:text-brand"
        @click="emit('period', key)"
      >
        {{ name }}
      </button>
    </div>
    <div
      class="relative h-52"
      data-testid="risk-history"
    >
      <VChart
        :option="option"
        autoresize
      />
      <div
        class="absolute inset-[12px_12px_26px_30px] cursor-crosshair"
        @mousemove="preview = toIndex($event)"
        @mouseleave="preview = undefined"
        @click="emit('lock', toIndex($event))"
      >
        <div
          class="pointer-events-none absolute h-full border-l border-brand"
          :style="{ left: marker }"
        >
          <i
            v-if="data.risk.score[cursor] != null"
            class="absolute size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border border-card bg-brand"
            :style="{ top: 100 - data.risk.score[cursor]! + '%' }"
          />
        </div>
      </div>
    </div>
    <div
      class="relative mb-2 h-20"
      aria-label="基准归一化走势"
    >
      <VChart
        :option="benchmark"
        autoresize
      />
      <div
        class="absolute inset-[8px_12px_8px_30px] cursor-crosshair"
        @mousemove="preview = toIndex($event)"
        @mouseleave="preview = undefined"
        @click="emit('lock', toIndex($event))"
      >
        <div
          class="pointer-events-none absolute h-full border-l border-brand"
          :style="{ left: marker }"
        />
      </div>
    </div>
    <p
      class="text-xs tabular-nums"
      data-testid="risk-preview"
    >
      {{ preview == null ? '回看' : '预览' }} {{ data.sessions[cursor] }} · {{ scoreText(data.risk.score[cursor]) }} 分
      · 基准 20 日
      <span :class="tone(data.risk.benchmark20[cursor])">{{ pct(data.risk.benchmark20[cursor]) }}</span>
    </p>
    <p class="mt-1 text-xs text-muted-foreground">
      下图 {{ identity(data.meta.benchmark) }} · 窗口首个有效日 = 100 · 当前
      {{ num(data.risk.benchmarkIndex[cursor], 2) }} · 点图锁定
    </p>
    <div class="my-4 flex flex-wrap gap-3 border-t pt-4 text-sm font-medium">
      <button
        v-for="(label, i) in ['当日贡献', '近 5 日推动']"
        :key="label"
        :aria-pressed="change === !!i"
        class="aria-pressed:text-brand"
        @click="change = !!i"
      >
        {{ label }}
      </button>
    </div>
    <div
      v-for="(list, i) in ranks"
      :key="i"
      class="mb-3 space-y-1 text-xs"
    >
      <p class="text-muted-foreground">
        {{ i ? '主要拖累' : '主要推高' }} · 分
      </p>
      <button
        v-for="row in list"
        :key="row.pairKey"
        class="flex w-full items-center justify-between gap-2 rounded-md py-1 text-left hover:bg-muted"
        :class="{ 'text-brand': active === row.pairKey }"
        @click="emit('pick', row.pairKey)"
      >
        <span>{{ row.name }} {{ change ? row.membership : '' }}</span><b :class="tone(row[metric])">{{ signed(row[metric]) }}</b>
      </button>
      <p v-if="!list.length">
        {{ data.risk[change ? 'delta5' : 'score'][index] == null ? '分数不足，暂无归因' : '无' }}
      </p>
    </div>
    <p class="text-xs leading-5 text-muted-foreground">
      当日贡献相对中性 50 分。近 5 日推动含成分进出和权重变化，点选可查看拆解。
    </p>
  </section>
</template>
