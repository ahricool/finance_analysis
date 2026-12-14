<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { displayTimezoneLabel, formatLocalMinute, getDisplayTimezone, localDateTimeToUtcIso } from '@/utils/format';
import { equityPresets, useAccountEquity } from '@/composables/useAccountEquity';
import type { EquityPoint } from '@/api/accountEquity';
import type { Environment } from '@/api/cryptoStrategy';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import AppDateTimePicker from '@/components/app/AppDateTimePicker.vue';
import { Button } from '@/components/ui/button';
import { ChartNoAxesCombined } from 'lucide-vue-next';
import VChart from 'vue-echarts';
import { graphic, use } from 'echarts/core';
import { LineChart } from 'echarts/charts';
import { GridComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import { useTheme } from '@/composables/useTheme';

use([LineChart, GridComponent, TooltipComponent, CanvasRenderer]);
const props = defineProps<{ environment: Environment; points: EquityPoint[]; unit: string }>();
const { range, points, reduced, loading, error, retry } = useAccountEquity(props);
const editing = ref(false);
const start = ref('');
const end = ref('');
const rangeError = computed(() => {
  if (!start.value || !end.value) return '请选择开始和结束时间';
  if (start.value > end.value) return '结束时间不能早于开始时间';
  if ([start.value, end.value].some(value => formatLocalMinute(Date.parse(localDateTimeToUtcIso(value))) !== value)) {
    return '所选时间在夏令时切换时不存在，请重新选择';
  }
  return '';
});

function toggleEditor() {
  if (editing.value) {
    editing.value = false;
    return;
  }
  const current = range.value;
  const now = Date.now();
  start.value = formatLocalMinute(typeof current === 'number'
    ? (Number.isFinite(current) ? now - current : first.value?.[0] ?? now)
    : Date.parse(current.start));
  end.value = formatLocalMinute(typeof current === 'number' ? now : Date.parse(current.end) - 60_000);
  editing.value = true;
}

watch(getDisplayTimezone, (_, previous) => {
  if (!editing.value) return;
  for (const input of [start, end]) {
    if (input.value) input.value = formatLocalMinute(Date.parse(localDateTimeToUtcIso(input.value, previous)));
  }
});

function applyRange() {
  if (rangeError.value) return;
  // Include the entire selected end minute, even with sub-second sample timestamps.
  range.value = {
    start: localDateTimeToUtcIso(start.value),
    end: new Date(Date.parse(localDateTimeToUtcIso(end.value)) + 60_000).toISOString(),
  };
  editing.value = false;
}

const { resolvedTheme } = useTheme();
const amount = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const samples = computed(() => points.value.map(({ time, equity }): [number, number | null] => {
  const value = equity != null && String(equity).trim() ? Number(equity) : NaN;
  return [Date.parse(time), Number.isFinite(value) ? value : null];
}).filter(([time]) => Number.isFinite(time)).sort((a, b) => a[0] - b[0]));
const valid = computed(() => samples.value.filter((p): p is [number, number] => p[1] !== null));
const first = computed(() => valid.value[0]);
const latest = computed(() => valid.value.at(-1));
const change = computed(() => latest.value && first.value && valid.value.length > 1
  ? Number((latest.value[1] - first.value[1]).toFixed(2)) || 0 : null);
const span = computed(() => {
  if (!first.value || !latest.value) return '';
  const from = formatLocalMinute(first.value[0]).replace('T', ' ');
  const to = formatLocalMinute(latest.value[0]).replace('T', ' ');
  return from === to ? to : [from, from.slice(0, 10) === to.slice(0, 10) ? to.slice(11) : to].join(' – ');
});
const options = computed(() => {
  const formatter = new Intl.DateTimeFormat('zh-CN', {
    timeZone: getDisplayTimezone(), year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  });
  const duration = (latest.value?.[0] ?? 0) - (first.value?.[0] ?? 0);
  const tick = new Intl.DateTimeFormat('zh-CN', {
    timeZone: getDisplayTimezone(), hourCycle: 'h23',
    ...(duration <= 86_400_000 ? { hour: '2-digit', minute: '2-digit' }
      : duration <= 3 * 86_400_000 ? { day: '2-digit', hour: '2-digit', minute: '2-digit' }
        : duration <= 180 * 86_400_000 ? { month: '2-digit', day: '2-digit' } : { year: 'numeric', month: '2-digit' }),
  });
  const axisPointer = { label: { formatter: ({ value }: { value: number }) => formatter.format(value) } };
  const dark = resolvedTheme.value === 'dark';
  const ink = dark ? '#abb7c6' : '#566579';
  const line = dark ? '#80b4ff' : '#356cc1';
  return {
    animation: false, useUTC: true,
    grid: { containLabel: true, left: 4, right: 14, top: 12, bottom: 6 },
    tooltip: {
      trigger: 'axis', confine: true, backgroundColor: dark ? '#202936' : '#fff',
      textStyle: { color: ink }, axisPointer: { type: 'line', lineStyle: { color: line, type: 'dashed' } },
      valueFormatter: (value: unknown) => typeof value === 'number' ? amount.format(value) + ' ' + props.unit : '—',
    },
    xAxis: { type: 'time', axisPointer, splitNumber: 4, axisTick: { show: false }, axisLine: { show: false },
      axisLabel: { color: ink, fontSize: 10, hideOverlap: true, formatter: (value: number) => tick.format(value) } },
    yAxis: { type: 'value', scale: true, splitNumber: 4, axisLabel: { color: ink, fontSize: 10 },
      splitLine: { lineStyle: { type: 'dashed', color: dark ? '#333d4b' : '#dce2eb' } } },
    series: [{ name: '账户权益', type: 'line', data: samples.value, showSymbol: true,
      symbol: 'circle', symbolSize: (_value: unknown, params: { dataIndex: number }) => {
        const i = params.dataIndex;
        return samples.value[i + 1]?.[1] == null || samples.value[i - 1]?.[1] == null ? 5 : 0;
      },
      lineStyle: { width: 2 }, itemStyle: { color: line },
      areaStyle: { color: new graphic.LinearGradient(0, 0, 0, 1, [
        { offset: 0, color: dark ? 'rgba(128,180,255,.23)' : 'rgba(53,108,193,.17)' },
        { offset: 1, color: 'rgba(80,140,220,0)' },
      ]) },
    }],
  };
});
</script>

<template>
  <figure class="min-w-0 rounded-xl border bg-card p-5">
    <figcaption class="flex flex-wrap items-baseline justify-between gap-2">
      <h2 class="text-base font-semibold">
        账户权益曲线
      </h2>
      <span class="text-xs text-muted-foreground">{{ unit }} · {{ displayTimezoneLabel() }}</span>
    </figcaption>
    <div
      class="mt-3 flex flex-wrap items-center gap-1 rounded-lg bg-muted/60 p-1"
      role="group"
      aria-label="权益曲线时间范围"
    >
      <Button
        v-for="preset in equityPresets"
        :key="preset.label"
        variant="ghost"
        size="sm"
        class="h-7 flex-1 px-2 text-xs text-muted-foreground aria-pressed:bg-card aria-pressed:text-foreground aria-pressed:shadow-sm"
        :aria-pressed="range === preset.duration"
        @click="range = preset.duration; editing = false"
      >
        {{ preset.label }}
      </Button>
      <Button
        variant="ghost"
        size="sm"
        class="h-7 flex-1 px-2 text-xs text-muted-foreground aria-pressed:bg-card aria-pressed:text-foreground aria-pressed:shadow-sm"
        :aria-pressed="typeof range !== 'number'"
        :aria-expanded="editing"
        @click="toggleEditor"
      >
        自定义
      </Button>
    </div>
    <div
      v-if="editing"
      class="mt-3 flex flex-wrap items-end gap-2"
    >
      <AppDateTimePicker
        v-model="start"
        class="flex-[1_1_12rem]"
        label="开始时间"
        :clearable="false"
      />
      <AppDateTimePicker
        v-model="end"
        class="flex-[1_1_12rem]"
        label="结束时间"
        :clearable="false"
      />
      <Button
        class="h-10"
        :disabled="!!rangeError"
        @click="applyRange"
      >
        应用
      </Button>
      <p
        v-if="rangeError"
        role="alert"
        class="w-full text-xs text-destructive"
      >
        {{ rangeError }}
      </p>
    </div>
    <AppApiErrorAlert
      v-if="error"
      class="mt-3"
      :error="error"
      action-label="重试"
      @action="retry++"
      @dismiss="error = undefined"
    />
    <template v-if="latest">
      <div class="mt-3 flex flex-wrap items-baseline gap-x-3 gap-y-1 tabular-nums">
        <strong class="text-2xl font-semibold tracking-tight">{{ amount.format(latest[1]) }}</strong>
        <span
          v-if="change !== null"
          class="text-xs text-muted-foreground"
        >
          区间权益变化
          <span :class="{ 'text-market-up': change > 0, 'text-market-down': change < 0 }">
            {{ change > 0 ? '+' : '' }}{{ amount.format(change) }}
          </span>
        </span>
        <span class="ml-auto text-xs text-muted-foreground">{{ span }}{{ reduced ? ' · 已采样' : '' }}</span>
      </div>
      <div class="mt-2 h-48 w-full sm:h-56">
        <VChart
          :option="options"
          autoresize
        />
      </div>
    </template>
    <div
      v-else-if="!error"
      role="status"
      class="mt-4 flex min-h-48 flex-col items-center justify-center gap-2 rounded-lg bg-muted/40 text-sm text-muted-foreground"
    >
      <ChartNoAxesCombined
        class="size-6"
        aria-hidden="true"
      />
      {{ loading ? '正在加载权益记录…' : '所选时间范围内暂无权益记录' }}
    </div>
  </figure>
</template>
