<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue';
import { aggregateStockBars, fiveYearStart, type StockKlinePeriod } from '@/utils/stockKline';
import { dailyPatternMarketDate } from '@/utils/dailyPatterns';
import type { DailyBar } from '@/api/marketData';
import { marketDataApi } from '@/api/marketData';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import MarketKLineChart from '../MarketKLineChart.vue';
import TableExpansionPanel from '../TableExpansionPanel.vue';
import { queueTableRequest } from '@/utils/tableRequests';

const props = withDefaults(defineProps<{ symbol: string; period?: StockKlinePeriod }>(), { period: '1d' });
const daily = shallowRef<DailyBar[]>([]);
const bars = computed(() => aggregateStockBars(daily.value, props.period).map(b => ({
  timestamp: Date.parse(b.tradeDate + 'T00:00:00Z'), open: b.open, high: b.high, low: b.low,
  close: b.close, volume: b.volume, turnover: b.amount ?? undefined,
})));
const loading = ref(false);
const error = shallowRef<ParsedApiError | null>(null);
const revision = ref(0);
watch([() => props.symbol, revision], async ([symbol], _, cleanup) => {
  const request = new AbortController();
  cleanup(() => request.abort());
  daily.value = [];
  error.value = null;
  loading.value = true;
  try {
    const market = /\.(SH|SZ|BJ)$/i.test(symbol) ? 'CN' : /\.HK$/i.test(symbol) ? 'HK' : 'US';
    const start = fiveYearStart(dailyPatternMarketDate(market, new Date()));
    const result = await queueTableRequest(request.signal, () => marketDataApi.dailyBars(symbol, undefined, start, request.signal));
    if (!request.signal.aborted) daily.value = result.items;
  } catch (reason) {
    const parsed = getParsedApiError(reason);
    if (!request.signal.aborted && parsed.status !== 404) error.value = parsed;
  } finally {
    if (!request.signal.aborted) loading.value = false;
  }
}, { immediate: true });
</script>

<template>
  <TableExpansionPanel>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="revision++"
    />
    <p
      v-if="bars.length && period !== '1d'"
      class="text-xs text-muted-foreground"
    >
      由前复权日 K 聚合；首尾周期可能不完整，缺失交易日不补零。
    </p>
    <MarketKLineChart
      v-if="!error && bars.length"
      :symbol="symbol"
      :period="period"
      :bars="bars"
    />
    <p
      v-else-if="!error"
      class="py-8 text-center text-sm text-muted-foreground"
    >
      {{ loading ? '加载日 K 线…' : '无数据' }}
    </p>
  </TableExpansionPanel>
</template>
