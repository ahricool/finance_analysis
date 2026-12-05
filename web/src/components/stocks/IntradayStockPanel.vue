<script setup lang="ts">
import { displayTimezoneLabel, getDisplayTimezone } from '@/utils/format';
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import type { OverlayCreate } from 'klinecharts';
import { fetchIntradayMarket, type IntradayBar, type IntradaySnapshot, type PatternEvent } from '@/api/intradayMarket';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import ApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import MarketKLineChart from '@/components/market-data/MarketKLineChart.vue';
import TableExpansionPanel from '@/components/market-data/TableExpansionPanel.vue';
import TradingSessionLegend from '@/components/market-data/TradingSessionLegend.vue';
import { tradingSessionOverlays } from '@/components/market-data/tradingSessionOverlay';
import { intradayPatternOverlays } from './intradayPatternOverlay';
import { Button } from '@/components/ui/button';
import TrendStatus from './TrendStatus.vue';
import PatternStatus from './PatternStatus.vue';
import IntradayDirectionStatus from './IntradayDirectionStatus.vue';
import { useCurrentTime } from '@/composables/useCurrentTime';
import { useTheme } from '@/composables/useTheme';

import { aggregateStockMinutes } from '@/utils/stockMinuteKline';
import type { MinuteKlinePeriod } from '@/utils/stockKline';
import { queueTableRequest } from '@/utils/tableRequests';

const props = withDefaults(defineProps<{ symbol: string; market: 'CN' | 'HK' | 'US'; period?: MinuteKlinePeriod }>(), { period: '1m' });
const isNative = computed(() => props.period === '1m');
const snapshot = shallowRef<IntradaySnapshot | null>(null);
const rows = shallowRef<IntradayBar[]>([]);
const error = shallowRef<ParsedApiError | null>(null);
const loading = ref(true);
const selected = shallowRef<PatternEvent | null>(null);
const selectedEvents = shallowRef<PatternEvent[]>([]);
const { resolvedTheme } = useTheme();
function clearSelection() { selected.value = null; selectedEvents.value = []; }
const now = useCurrentTime(1_000);
const timezone = computed(getDisplayTimezone);
const toChartBar = (bar: IntradayBar) => ({ ...bar, turnover: bar.turnover ?? undefined });
const aggregated = computed(() => aggregateStockMinutes(rows.value, props.period, props.market, Date.now()));
const bars = computed(() => aggregated.value.bars.map(toChartBar));
const current = computed(() => aggregated.value.current ? toChartBar(aggregated.value.current) : null);
const periodLabel = computed(() => ({ '1m': '1分钟', '5m': '5分钟', '15m': '15分钟', '1h': '1小时' })[props.period]);
watch(() => props.period, clearSelection);
const quote = computed(() => snapshot.value?.quote);
const minuteSource = computed(() => rows.value.at(-1)?.source === 'tencent_intraday' ? '腾讯' : '新浪');
const sourceLabel = computed(() => `${props.market === 'CN' ? minuteSource.value : 'Longbridge'} · 原生分钟线 · ${displayTimezoneLabel()}`);
const referencePrice = computed(() => {
  const price = props.market === 'CN' ? quote.value?.preClose : null;
  return price != null && Number.isFinite(price) && price > 0 ? price : undefined;
});
let request: AbortController | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
let generation = 0;
let stopped = false;
let missing = false;

function fmt(value: number | null | undefined) { return value == null ? '—' : value.toLocaleString('zh-CN', { maximumFractionDigits: 3 }); }
function time(value: string | number | null | undefined) {
  return value == null ? '—' : new Date(value).toLocaleString('zh-CN', { timeZone: timezone.value, hour12: false });
}
async function load() {
  if (stopped || request) return;
  const owned = generation;
  const controller = new AbortController();
  request = controller;
  try {
    const since = rows.value.at(-1)?.timestamp;
    const value = await queueTableRequest(controller.signal, () => fetchIntradayMarket(props.symbol, since == null ? undefined : new Date(since).toISOString(), controller.signal, snapshot.value?.historyVersion));
    if (stopped || generation !== owned) return;
    const merged = new Map((value.reset || value.fullSnapshot ? [] : rows.value).map(row => [row.timestamp, row]));
    for (const row of value.items) merged.set(row.timestamp, row);
    rows.value = [...merged.values()].sort((a, b) => a.timestamp - b.timestamp);
    snapshot.value = value;
    if (value.reset || (selected.value && !value.events.some(event => event.observedAt === selected.value?.observedAt &&
      event.patternType === selected.value?.patternType && event.stage === selected.value?.stage))) clearSelection();
    error.value = null;
  } catch (reason) {
    if (!stopped && generation === owned && !controller.signal.aborted) {
      const parsed = getParsedApiError(reason);
      if (parsed.status === 404) { missing = true; rows.value = []; snapshot.value = null; error.value = null; return; }
      error.value = parsed;
    }
  } finally {
    if (generation === owned) {
      request = null;
      loading.value = false;
      if (!stopped && !missing) timer = setTimeout(() => { void load(); }, 5_000);
    }
  }
}
watch(() => [props.symbol, props.market], () => {
  generation++; missing = false;
  request?.abort(); request = null; clearTimeout(timer);
  snapshot.value = null; rows.value = []; clearSelection(); error.value = null; loading.value = true;
  void load();
}, { immediate: true });
onBeforeUnmount(() => { stopped = true; generation++; request?.abort(); clearTimeout(timer); });

const overlays = computed<OverlayCreate[]>(() => {
  const result = isNative.value ? intradayPatternOverlays(snapshot.value?.events ?? [], rows.value, resolvedTheme.value === 'dark', events => {
    selectedEvents.value = events;
    selected.value = events[0] ?? null;
  }) : [];
  if (props.market === 'US') result.unshift(...tradingSessionOverlays(isNative.value ? rows.value :
    [...aggregated.value.bars, ...(aggregated.value.current ? [aggregated.value.current] : [])]));
  if (referencePrice.value != null) result.push({
    name: 'intradayBaseline', id: 'intraday-baseline', groupId: 'intraday-baseline', lock: true,
    points: [{ timestamp: bars.value[0]?.timestamp ?? current.value?.timestamp ?? 0, value: referencePrice.value }],
    extendData: { dark: resolvedTheme.value === 'dark' },
  });
  const evidence = selected.value;
  for (const [label, value] of [['参考位', evidence?.referenceLevel], ['失效位', evidence?.invalidationPrice]] as const) {
    if (value != null) result.push({ name: 'priceLine', id: `intraday-${label}`, groupId: 'intraday-levels', lock: true,
      points: [{ timestamp: rows.value.at(-1)?.timestamp ?? 0, value }], extendData: label });
  }
  return result;
});
</script>

<template>
  <TableExpansionPanel data-testid="intraday-panel">
    <div class="flex flex-wrap items-center justify-between gap-2 text-sm">
      <strong>{{ market === 'US' ? '最近24小时' : '最近交易日 · ' + (snapshot?.tradingDate ?? (loading ? '加载中' : '—')) }} · {{ periodLabel }} K 线</strong>
      <span class="text-xs text-muted-foreground">{{ sourceLabel }}</span>
    </div>
    <ApiErrorAlert
      v-if="error"
      :error="error"
    />
    <div
      v-if="loading"
      class="py-8 text-center text-sm text-muted-foreground"
    >
      加载分钟行情…
    </div>
    <div
      v-else
      class="grid min-w-0 gap-4 xl:grid-cols-[minmax(0,1fr)_240px]"
    >
      <div class="min-w-0">
        <TradingSessionLegend
          v-if="market === 'US' && rows.length"
          class="mb-2"
        />
        <MarketKLineChart
          v-if="bars.length || current"
          :key="market === 'US' ? symbol : snapshot?.tradingDate"
          :symbol="symbol"
          :period="period"
          live-snapshot
          :full-minute-window="market === 'US'"
          :bars="bars"
          :current="current"
          :overlays="overlays"
          :timezone="timezone"
          :reference-price="referencePrice"
        />
        <p
          v-else
          class="py-12 text-center text-sm text-muted-foreground"
        >
          无数据 · {{ rows.length ? '当前周期内连续分钟线不足' : (market === 'US' ? '暂无最近24小时分钟线' : '暂无最近交易日分钟线') }}，等待采集；缺失区间不会补造。
        </p>
        <p
          v-if="market === 'CN'"
          class="mt-2 text-xs text-muted-foreground"
        >
          分钟线来自上游 OHLC；缺失分钟不会补造，缺口会中断正式指标的连续窗口。
        </p>
        <p
          v-if="isNative && rows.length"
          class="mt-2 text-xs text-muted-foreground"
        >
          <span class="text-market-up">▴ 多</span> · <span class="text-market-down">▾ 空</span> · ◇ 中性；同一分钟显示最新事件方向，点击标记查看详情与关键价位。
        </p>
        <p
          v-if="!isNative"
          class="mt-2 text-xs text-muted-foreground"
        >
          由原生1分钟 K 线聚合，按交易时段切分；不完整历史周期不补造。分钟形态及预测请切回1min。
        </p>
        <div
          v-if="selected"
          class="mt-3 space-y-2 rounded border p-3 text-sm"
          data-testid="intraday-pattern-evidence"
          aria-live="polite"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <strong>{{ selected.patternName }} · {{ selected.stage === 'confirmed' ? '已确认' : selected.stage === 'forming' ? '形成中' : '观察中' }}</strong>
            <Button
              size="sm"
              variant="ghost"
              @click="clearSelection"
            >
              收起详情
            </Button>
          </div>
          <div
            v-if="selectedEvents.length > 1"
            class="flex flex-wrap gap-1"
            role="group"
            aria-label="同一分钟的形态事件"
          >
            <Button
              v-for="(event, index) in selectedEvents"
              :key="index"
              size="sm"
              :variant="selected === event ? 'secondary' : 'ghost'"
              :aria-pressed="selected === event"
              @click="selected = event"
            >
              {{ event.patternName }} · {{ event.stage === 'confirmed' ? '已确认' : event.stage === 'forming' ? '形成中' : '观察中' }}
            </Button>
          </div>
          <p class="text-xs text-muted-foreground">
            首次观测：{{ time(selected.observedAt) }} · Quality {{ selected.qualityScore }}
          </p>
          <p>参考位 {{ fmt(selected.referenceLevel) }} / 失效位 {{ fmt(selected.invalidationPrice) }}</p>
          <p
            v-for="reason in selected.reasons"
            :key="reason"
            class="text-xs text-muted-foreground"
          >
            {{ reason }}
          </p>
        </div>
      </div>
      <aside class="space-y-4 text-sm">
        <div>
          <p class="text-xs text-muted-foreground">
            最新价 / 当日涨跌幅
          </p><p>{{ fmt(quote?.lastPrice) }} / {{ fmt(quote?.changePct) }}%</p>
        </div>
        <div>
          <p class="mb-1 text-xs text-muted-foreground">
            趋势持续
          </p><TrendStatus :trend="quote?.trend1m" />
        </div>
        <div>
          <p class="mb-1 text-xs text-muted-foreground">
            最近形态
          </p><PatternStatus :pattern="quote?.pattern1m" />
        </div>
        <div>
          <p class="mb-1 text-xs text-muted-foreground">
            日内方向状态
          </p><IntradayDirectionStatus
            :quote="quote"
            :market-type="market"
            :now="now"
          />
        </div>
        <div class="text-xs text-muted-foreground">
          <p>行情：{{ time(quote?.eventTime) }}</p><p>接收：{{ time(quote?.receivedAt) }}</p><p>已采集 {{ rows.length }} 根 · 部分分钟 {{ rows.filter(row => row.partial).length }} 根</p>
        </div>
      </aside>
    </div>
  </TableExpansionPanel>
</template>
