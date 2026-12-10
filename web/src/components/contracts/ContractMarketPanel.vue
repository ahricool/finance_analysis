<script setup lang="ts">
import { displayTimezoneLabel, getDisplayTimezone, formatFullDateTimeWithTimezone as time } from '@/utils/format';
import { computed, ref, watch } from 'vue';
import { structureLabels, structurePhases } from '@/components/intraday-options/labels';
import { detectDailyPatterns, type DailyPatternEvent } from '@/utils/dailyPatterns';
import { dailyPatternOverlays } from '@/components/market-data/dailyPatternOverlay';
import { useTheme } from '@/composables/useTheme';
import ContractMarketMetrics from './ContractMarketMetrics.vue';
import { type Candle, type ContractQuote } from '@/api/contracts';
import type { ParsedApiError } from '@/api/error';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import TableExpansionPanel from '@/components/market-data/TableExpansionPanel.vue';
import MarketKLineChart from '@/components/market-data/MarketKLineChart.vue';
import { useCurrentTime } from '@/composables/useCurrentTime';
import { signedTextClass } from '@/utils/marketTone';

const props = withDefaults(defineProps<{
  row: ContractQuote;
  interval: '1m' | '1d';
  bars: Candle[];
  current: Candle | null;
  loading: boolean;
  error: ParsedApiError | null;
  showMetrics?: boolean;
}>(), { showMetrics: true });
const emit = defineEmits<{ retry: [] }>();
const now = useCurrentTime(5_000);
const periodMs = computed(() => props.interval === '1m' ? 60_000 : 86_400_000);
const newest = computed(() => props.current ?? props.bars.at(-1));
function isClosed(bar: Candle) {
  if (props.interval === '1m' && bar.closed != null) return bar.closed;
  return bar.closed !== false && bar.timestamp + periodMs.value <= now.value.getTime();
}
const closed = computed(() => props.bars.filter(isClosed));
const preview = computed(() => {
  const last = newest.value;
  if (!last) return null;
  if (props.interval === '1m' && last.closed != null) return last.closed ? null : last;
  const stamp = now.value.getTime();
  return last.timestamp <= stamp && last.timestamp + periodMs.value > stamp ? last : null;
});
const chartBars = computed(() => {
  // A new minute may arrive before the previous close. Keep its observed OHLC on the chart.
  const bars = props.interval === '1m'
    ? props.bars.filter(bar => bar.timestamp !== preview.value?.timestamp && (bar.closed === false || isClosed(bar)))
    : closed.value;
  return bars.map(bar => ({ ...bar }));
});
const chartCurrent = computed(() => preview.value ? { ...preview.value } : null);
const { resolvedTheme } = useTheme();
const selectedPattern = ref<DailyPatternEvent | null>(null);
watch(() => [props.row.symbol, props.interval], () => { selectedPattern.value = null; });
const dailyBars = computed(() => props.interval === '1d' ? closed.value.map(bar => ({
  ...bar, amount: bar.turnover, tradeDate: new Date(bar.timestamp).toISOString().slice(0, 10),
})) : []);
const patterns = computed(() => detectDailyPatterns(dailyBars.value, { marketDate: now.value.toISOString().slice(0, 10) }));
const overlays = computed(() => dailyPatternOverlays(patterns.value, dailyBars.value, resolvedTheme.value === 'dark',
  event => { selectedPattern.value = event; }));
const precision = computed(() => {
  const price = props.row.quote?.price ?? newest.value?.close ?? 1;
  return price >= 100 ? 2 : price > 0 ? Math.max(2, Math.min(10, 3 - Math.floor(Math.log10(price)))) : 2;
});
const quoteDelayed = computed(() => !!props.row.quote && Math.abs(now.value.getTime() - props.row.quote.timestamp) > 60_000);
const minuteDelayed = computed(() => props.interval === '1m' && !!newest.value && now.value.getTime() - newest.value.timestamp > 120_000);
function price(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? '—' : value.toLocaleString('en-US', { maximumFractionDigits: precision.value });
}
function percent(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`;
}

function ma(length: number) {
  const window = closed.value.slice(-length);
  if (window.length !== length || window.some((bar, i) => i > 0 && bar.timestamp - window[i - 1]!.timestamp !== periodMs.value)) return null;
  return window.reduce((total, bar) => total + bar.close, 0) / length;
}
const maPeriods = computed(() => props.interval === '1m' ? [20] : [5, 10, 20]);
</script>

<template>
  <TableExpansionPanel data-testid="contract-market-panel">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div>
        <strong class="text-sm">{{ row.symbol }} · {{ interval === '1m' ? '最近 24 小时分钟行情' : '日线行情' }}</strong>
        <p class="text-xs text-muted-foreground">
          {{ interval === '1m' ? 'Binance 原生分钟线' : '交易所日线 · 已收盘历史与当日预览' }} · {{ displayTimezoneLabel() }}
          <span v-if="minuteDelayed"> · 分钟行情延迟</span>
        </p>
      </div>
    </div>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="emit('retry')"
    />
    <div class="grid min-w-0 gap-4 xl:grid-cols-[minmax(0,1fr)_240px]">
      <div class="min-w-0">
        <MarketKLineChart
          v-if="chartBars.length || preview"
          :key="row.symbol + interval"
          :symbol="row.symbol"
          :period="interval"
          :bars="chartBars"
          :current="chartCurrent"
          :price-precision="precision"
          :timezone="interval === '1m' ? getDisplayTimezone() : undefined"
          live-snapshot
          contract-forecast
          :overlays="overlays"
        />
        <div
          v-else
          class="flex min-h-60 items-center justify-center text-sm text-muted-foreground"
        >
          {{ loading ? '行情加载中…' : '无数据 · 暂无 K 线' }}
        </div>
        <p
          v-if="interval === '1m' && row.analysis?.structure"
          class="mt-2 flex items-center gap-2 text-sm"
        >
          <strong>{{ structureLabels[row.analysis.structure.kind] }}</strong>
          <span class="text-muted-foreground">{{ structurePhases[row.analysis.structure.phase] }}</span>
          <small v-if="row.analysis.structure.reference || now.getTime() - row.analysis.as_of >= 90000">参考</small>
        </p>
        <p
          v-if="interval === '1d' && (selectedPattern || patterns.length)"
          class="mt-2 text-sm"
        >
          <strong>{{ (selectedPattern ?? patterns.at(-1))?.name }}</strong>
          <span class="ml-2 text-muted-foreground">{{ (selectedPattern ?? patterns.at(-1))?.date }}</span>
        </p>
      </div>
      <aside
        class="space-y-3 text-sm"
        data-testid="contract-indicators"
      >
        <dl v-if="showMetrics">
          <dt class="text-xs text-muted-foreground">
            最新价 / 24h 涨跌幅<span v-if="quoteDelayed"> · 延迟</span>
          </dt>
          <dd class="tabular-nums">
            {{ price(row.quote?.price) }} / <span :class="signedTextClass(row.quote?.change_pct)">{{ percent(row.quote?.change_pct) }}</span>
          </dd>
        </dl>
        <div class="border-t pt-3">
          <p class="text-xs text-muted-foreground">
            {{ interval === '1m' ? '分钟' : '日线' }}均线 · 已结束 K 线
          </p>
          <dl class="mt-1 grid grid-cols-2 gap-x-2 gap-y-1 tabular-nums">
            <template
              v-for="length in maPeriods"
              :key="length"
            >
              <dt>MA{{ length }}</dt><dd class="text-right">
                {{ price(ma(length)) }}
              </dd>
            </template>
          </dl>
          <p class="mt-1 text-xs text-muted-foreground">
            连续窗口不足时留空
          </p>
        </div>
        <div class="border-t pt-3">
          <p class="text-xs text-muted-foreground">
            最新 K 线{{ preview ? '（预览）' : '' }}
          </p>
          <dl class="mt-1 grid grid-cols-2 gap-x-2 gap-y-1 tabular-nums">
            <dt>开盘</dt><dd class="text-right">
              {{ price(newest?.open) }}
            </dd>
            <dt>最高</dt><dd class="text-right">
              {{ price(newest?.high) }}
            </dd>
            <dt>最低</dt><dd class="text-right">
              {{ price(newest?.low) }}
            </dd>
            <dt>收盘</dt><dd class="text-right">
              {{ price(newest?.close) }}
            </dd>
          </dl>
        </div>
        <div class="space-y-1 text-xs text-muted-foreground">
          <p>行情：{{ time(row.quote?.timestamp) }}</p>
          <p>K 线：{{ time(newest?.timestamp) }}</p>
          <p>已采集 {{ chartBars.length + (preview ? 1 : 0) }} 根</p>
        </div>
      </aside>
    </div>
    <ContractMarketMetrics
      v-if="showMetrics"
      :row="row"
      :fallback-price="newest?.close"
    />
  </TableExpansionPanel>
</template>
