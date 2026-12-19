<script setup lang="ts">
import { formatSecurityLabel } from '@/utils/security';
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { dispose, init, utils, type FormatDate, type Chart, type OverlayCreate, type KLineData,
  type CandleTooltipLegendsCustomCallback } from 'klinecharts';
import { useSecurityName } from '@/composables/useSecurityName';
import { useTheme } from '@/composables/useTheme';
import { Button } from '@/components/ui/button';
import { readMarketCanvasColors } from '@/utils/marketColors';
import type { DailyForecast } from '@/api/marketData';
import { DAILY_FORECAST_OVERLAY_ID, forecastOverlay } from './kronosForecastOverlay';
import KronosForecastPanel from './KronosForecastPanel.vue';
import type { ChartAnnotation } from './chartAnnotation';
import { sessionStyles } from './tradingSessionOverlay';
import type { TradeSession } from '@/api/intradayMarket';

const props = defineProps<{
  symbol: string;
  period: '1m' | '5m' | '15m' | '1h' | '4h' | '1d' | '1w' | '1M' | '1y';
  pricePrecision?: number;
  bars: KLineData[];
  dailyForecast?: DailyForecast | null;
  current?: KLineData | null;
  liveSnapshot?: boolean;
  sourceKey?: string;
  focusTimestamp?: number;
  focusRequest?: number;
  overlays?: ChartAnnotation[];
  timezone?: string;
  referencePrice?: number;
  fullMinuteWindow?: boolean;
}>();
const intraday = computed(() => ['1m', '5m', '15m', '1h', '4h'].includes(props.period));
const stockCode = computed(() => /\.(US|SH|SZ|BJ|HK)$/i.test(props.symbol) ? props.symbol : null);
const stockName = useSecurityName(stockCode, null);
const chartLabel = computed(() => stockCode.value ? formatSecurityLabel(stockCode.value, stockName.value) : props.symbol);
const element = ref<HTMLElement>();
const { resolvedTheme } = useTheme();
const showForecast = ref(true);
const dayTimestamp = (day: string) => Date.parse(`${day}T00:00:00Z`);
const DAY_MS = 86_400_000;
const lastDailyTimestamp = computed(() => props.bars.at(-1)?.timestamp);
const dailyForecast = computed(() => {
  const value = props.dailyForecast;
  return props.period === '1d' && value?.symbol === props.symbol &&
    props.bars.some(bar => bar.timestamp === dayTimestamp(value.anchorDate)) ? value : null;
});
const dailyFuture = computed(() => {
  const value = dailyForecast.value;
  const last = lastDailyTimestamp.value;
  if (!value || last == null) return [];
  return value.bars.map(({ tradeDate, ...bar }) => ({ ...bar, timestamp: dayTimestamp(tradeDate) }))
    .filter(bar => bar.timestamp > last);
});
const dailyProjection = computed(() => {
  const last = lastDailyTimestamp.value;
  return last == null ? [] : dailyFuture.value.map((bar, index) => ({
    ...bar, timestamp: last + (index + 1) * DAY_MS,
  }));
});
const forecastOverlayKey = computed(() => {
  const daily = dailyForecast.value;
  if (daily && dailyFuture.value.length) {
    return `${daily.symbol}:${daily.weightsRevision}:${daily.generatedAt}:${lastDailyTimestamp.value}:${dailyFuture.value.map(bar => bar.timestamp).join(',')}`;
  }
  return '';
});
let chart: Chart | null = null;
let observer: ResizeObserver | undefined;
let appliedOverlayIds: string[] = [];
let drawnForecastId: string | undefined;
const hoveredId = ref<string>();
const hoveredHint = ref('');
const hintPosition = ref<{ left?: string; right?: string; top: string; transform?: string }>();
const forecastAnnotation = computed(() => {
  if (!showForecast.value) return null;
  const dark = resolvedTheme.value === 'dark';
  if (dailyForecast.value && dailyProjection.value.length) {
    return forecastOverlay(DAILY_FORECAST_OVERLAY_ID, 'Kronos 日 K 预测', dailyProjection.value, dark);
  }
  return null;
});
const hoverHint = computed(() => {
  if (!hoveredId.value) return undefined;
  const current = hoveredId.value === forecastAnnotation.value?.id
    ? forecastAnnotation.value : props.overlays?.find(item => item.id === hoveredId.value);
  return current?.hint === hoveredHint.value ? current.hint : undefined;
});
function clearHover() { hoveredId.value = undefined; }
function withHover(annotation: ChartAnnotation): OverlayCreate {
  if (!annotation.hint) return annotation;
  const { hint, ...overlay } = annotation;
  return { ...overlay,
    onMouseMove: event => {
      const pane = event.chart.getSize('candle_pane', 'main');
      if (pane && event.x != null && event.y != null) {
        const x = pane.left + event.x;
        const above = event.y > pane.height / 2;
        const width = element.value?.clientWidth ?? pane.width;
        const horizontal = x < width / 2
          ? { left: `${x + 12}px` }
          : { right: `${width - x + 12}px` };
        hintPosition.value = { ...horizontal, top: `${pane.top + event.y + (above ? -12 : 12)}px`,
          transform: above ? 'translateY(-100%)' : undefined };
        hoveredId.value = overlay.id;
        hoveredHint.value = hint;
      }
      overlay.onMouseMove?.(event);
    },
    onMouseLeave: event => { if (hoveredId.value === overlay.id) clearHover(); overlay.onMouseLeave?.(event); },
  };
}
let pushBar: ((bar: KLineData) => void) | undefined;

const candleTooltipLegends: CandleTooltipLegendsCustomCallback = ({ prev, current }, styles) => {
  const { defaultValue, color } = styles.tooltip.legend;
  const { upColor, downColor, noChangeColor } = styles.bar;
  let changeText = defaultValue;
  let amplitudeText = defaultValue;
  let changeColor = color;
  const baseline = props.referencePrice ?? prev?.close;
  if (current && baseline != null && Number.isFinite(baseline) && baseline > 0) {
    // Daily candles use the previous trading day’s close as the baseline.
    const change = (current.close - baseline) / baseline * 100;
    const amplitude = (current.high - current.low) / baseline * 100;
    if (Number.isFinite(change)) {
      changeText = `${change > 0 ? '+' : ''}${change.toFixed(2)}%`;
      changeColor = change > 0 ? upColor : change < 0 ? downColor : noChangeColor;
    }
    if (Number.isFinite(amplitude)) amplitudeText = `${amplitude.toFixed(2)}%`;
  }
  return [
    { title: '时间', value: '{time}' },
    ...(props.fullMinuteWindow && current?.tradeSession && sessionStyles[current.tradeSession as TradeSession]
      ? [{ title: '时段', value: sessionStyles[current.tradeSession as TradeSession].label }] : []),
    { title: '开盘', value: '{open}' },
    { title: '最高', value: '{high}' },
    { title: '最低', value: '{low}' },
    { title: '收盘', value: '{close}' },
    { title: '涨跌', value: { text: changeText, color: changeColor } },
    { title: '振幅', value: amplitudeText },
    { title: '成交量', value: '{volume}' },
  ];
};

function liveBar() {
  const bar = props.current;
  const last = props.bars.at(-1);
  return bar && (!last || bar.timestamp >= last.timestamp) ? bar : null;
}
function snapshotBars() {
  const bars = new Map(props.bars.map(bar => [bar.timestamp, bar]));
  const current = liveBar();
  if (current) bars.set(current.timestamp, current);
  return [...bars.values()].sort((a, b) => a.timestamp - b.timestamp);
}

function updateLiveSnapshot() {
  if (!chart || !pushBar) return;
  const previous = chart.getDataList();
  const next = snapshotBars();
  const last = previous.length - 1;
  for (let i = 0; i < previous.length; i++) {
    const before = previous[i]!;
    const after = next[i];
    const same = after && Object.keys(before).length === Object.keys(after).length &&
      Object.keys(before).every(key => before[key] === after[key]);
    if (same) continue;
    if (i === last && after?.timestamp === before.timestamp) {
      pushBar(after);
    } else {
      // A correction before the last candle, an insertion or a deletion needs a full reload.
      chart.resetData();
      return;
    }
  }
  for (const bar of next.slice(last + 1)) pushBar(bar);
}

function candleX(timestamp: number) {
  const point = chart?.convertToPixel({ timestamp }, { paneId: 'candle_pane' });
  return Array.isArray(point) ? undefined : point?.x;
}

function styles() {
  if (!chart) return;
  chart.setStyles(resolvedTheme.value);
  const dark = resolvedTheme.value === 'dark';
  const { up, down, muted } = readMarketCanvasColors(dark);
  const colors = { upColor: up, downColor: down, noChangeColor: muted };
  const family = getComputedStyle(document.body).fontFamily;
  chart.setStyles({
    xAxis: { tickText: { family } },
    yAxis: { tickText: { family } },
    crosshair: { horizontal: { text: { family } }, vertical: { text: { family } } },
    overlay: { text: { family } },
    candle: { bar: { ...colors, upBorderColor: up, downBorderColor: down,
      noChangeBorderColor: muted, upWickColor: up, downWickColor: down, noChangeWickColor: muted },
    priceMark: { high: { textFamily: family }, low: { textFamily: family }, last: { ...colors, text: { family } } },
    tooltip: { showRule: 'follow_cross', showType: 'rect', title: { family },
      legend: { family, defaultValue: '--', template: candleTooltipLegends } } },
    indicator: { bars: [colors], lastValueMark: { text: { family } },
      tooltip: { title: { family }, legend: { family } } },
  });
}
function destroy() {
  chart?.getDom('candle_pane', 'main')?.removeEventListener('pointerleave', clearHover);
  clearHover();
  pushBar = undefined;
  if (element.value && chart) dispose(element.value);
  chart = null;
  appliedOverlayIds = [];
  drawnForecastId = undefined;
}
function applyPriceRange() {
  if (!chart || (props.referencePrice == null && props.period !== '1m' && props.period !== '1d')) return;
  chart.overrideYAxis({ paneId: 'candle_pane', createRange: ({ defaultRange }) => {
    const reference = props.referencePrice ?? 0;
    const prices = Number.isFinite(reference) && reference > 0 ? [reference] : [];
    if (showForecast.value && dailyFuture.value.length && chart) {
      const visible = chart.getVisibleRange();
      const latestIndex = chart.getDataList().length - 1;
      if (visible.to > latestIndex) {
        for (const bar of dailyFuture.value) prices.push(bar.low, bar.high);
      }
    }
    if (!prices.length) return defaultRange;
    const low = Math.min(defaultRange.from, ...prices);
    const high = Math.max(defaultRange.to, ...prices);
    const padding = Math.max(high - low, reference * 0.002) * 0.05;
    const from = low - padding, to = high + padding, range = to - from;
    return { from, to, range, realFrom: from, realTo: to, realRange: range,
      displayFrom: from, displayTo: to, displayRange: range };
  } });
}
function applyOverlays() {
  if (!chart) return;
  // Remove only overlays owned by this prop, including groups removed in the new value.
  // User drawings and other chart-owned overlays must survive updates.
  for (const id of appliedOverlayIds) chart.removeOverlay({ id });
  appliedOverlayIds = [];
  if (props.overlays?.length) {
    const created = chart.createOverlay(props.overlays.map(withHover));
    appliedOverlayIds = (Array.isArray(created) ? created : [created]).filter((id): id is string => id != null);
  }
}
function fitDailyForecast() {
  if (!chart || props.period !== '1d') return;
  if (showForecast.value && dailyFuture.value.length) {
    chart.setOffsetRightDistance((dailyFuture.value.length + 1) * chart.getBarSpace().bar);
  } else if (drawnForecastId === DAILY_FORECAST_OVERLAY_ID) {
    chart.setOffsetRightDistance(80);
  }
}
function fitHistoryWindow() {
  if (!chart) return;
  const width = chart.getSize('candle_pane', 'main')?.width;
  const count = chart.getDataList().length;
  if (!width || !count) return;
  chart.setBarSpace(Math.min(10, width / (count + 2)));
  chart.setOffsetRightDistance(0);
  chart.scrollToRealTime();
}
function applyForecastOverlay() {
  if (!chart) return;
  if (drawnForecastId) chart.removeOverlay({ id: drawnForecastId });
  const annotation = forecastAnnotation.value;
  drawnForecastId = annotation?.id;
  if (annotation) chart.createOverlay([withHover(annotation)]);
}
function focusOnTimestamp(timestamp: number) {
  if (!chart) return;
  chart.scrollToTimestamp(timestamp);
  const width = chart.getSize('candle_pane', 'main')?.width;
  const x = candleX(timestamp);
  if (width && x != null) {
    chart.scrollByDistance(width / 2 - x);
  }
}
const formatDailyDate: FormatDate = ({ dateTimeFormat, timestamp, template }) => {
  const last = lastDailyTimestamp.value;
  if (dailyForecast.value && last != null && timestamp > last) {
    // The library assigns one calendar day to each future slot. Label the
    // compact forecast slots with their actual exchange session dates.
    const target = dailyFuture.value[(timestamp - last) / DAY_MS - 1];
    return showForecast.value && target ? utils.formatDate(dateTimeFormat, target.timestamp, template) : '';
  }
  return utils.formatDate(dateTimeFormat, timestamp, template);
};
function initialize() {
  destroy();
  if (!element.value) return;
  chart = init(element.value, { timezone: props.timezone ?? 'UTC', locale: 'zh-CN',
    ...(intraday.value && props.timezone ? { layout: { barSpaceLimit: { min: 0.25, max: 50 } } } : {}),
    ...(props.period === '1d' ? { formatter: { formatDate: formatDailyDate } } : {}) });
  if (!chart) return;
  chart.getDom('candle_pane', 'main')?.addEventListener('pointerleave', clearHover);
  styles();
  applyPriceRange();
  chart.createIndicator('VOL');
  if (['1d', '1w', '1M', '1y'].includes(props.period)) {
    chart.createIndicator({ name: 'MA', calcParams: [5, 10, 20], paneId: 'candle_pane' });
  }
  if (intraday.value && props.timezone) {
    chart.createIndicator({ name: 'MA', calcParams: [20], paneId: 'candle_pane' });
  }
  // KLineChart synchronizes price-series indicators (including MA) from the symbol precision.
  chart.setSymbol({ ticker: props.symbol, volumePrecision: intraday.value ? 4 : 0,
    ...(props.pricePrecision === undefined ? {} : { pricePrecision: props.pricePrecision }) });
  const periods = {
    '1m': { type: 'minute', span: 1 }, '5m': { type: 'minute', span: 5 },
    '15m': { type: 'minute', span: 15 }, '1h': { type: 'hour', span: 1 },
    '4h': { type: 'hour', span: 4 }, '1d': { type: 'day', span: 1 },
    '1y': { type: 'year', span: 1 }, '1w': { type: 'week', span: 1 }, '1M': { type: 'month', span: 1 },
  } as const;
  chart.setPeriod(periods[props.period]);
  chart.setDataLoader({
    getBars: ({ type, callback }) => {
      if (type !== 'init') { callback([], false); return; }
      const bars = snapshotBars();
      const previous = props.liveSnapshot ? chart?.getDataList() : undefined;
      const right = chart && previous?.length ? chart.getVisibleRange().to - 1 : -1;
      const anchor = previous?.[right];
      const oldX = anchor && candleX(anchor.timestamp);
      const followLatest = previous && right === previous.length - 1;
      callback(bars, false);
      if (anchor && oldX != null && bars.length) {
        // Preserve the rightmost visible candle, or the live edge if it was in view.
        const newX = candleX(followLatest ? bars.at(-1)!.timestamp : anchor.timestamp);
        if (newX != null) chart?.scrollByDistance(oldX - newX);
      } else if (props.focusTimestamp != null) {
        focusOnTimestamp(props.focusTimestamp);
      }
    },
    subscribeBar: ({ callback }) => { pushBar = callback; },
    unsubscribeBar: () => { pushBar = undefined; },
  });
  applyOverlays();
  fitDailyForecast();
  applyForecastOverlay();
}
watch(() => props.overlays, applyOverlays);
// Chart and API refreshes can reallocate the same data. Update the overlay only
// when a published forecast or its remaining target dates actually change.
watch([forecastOverlayKey, showForecast], () => {
  applyPriceRange();
  fitDailyForecast();
  applyForecastOverlay();
});
watch(resolvedTheme, applyForecastOverlay);
watch([() => props.focusTimestamp, () => props.focusRequest], ([timestamp, request], [, previousRequest]) => {
  // Live snapshots may add or remove a selected marker without a navigation request.
  if (props.liveSnapshot && request === previousRequest) return;
  if (timestamp != null) focusOnTimestamp(timestamp);
  else chart?.scrollToRealTime();
});
watch(() => [props.symbol, props.period, props.sourceKey, props.pricePrecision, props.timezone], initialize);
watch(() => props.referencePrice, applyPriceRange);
watch([() => props.bars, () => props.current], ([bars], [previousBars]) => {
  const bar = liveBar();
  if (bars === previousBars && bar && (!props.liveSnapshot || bar.timestamp >= (chart?.getDataList().at(-1)?.timestamp ?? 0))) {
    pushBar?.(bar);
  } else if (props.liveSnapshot) updateLiveSnapshot();
  else chart?.resetData();
});
watch(resolvedTheme, styles);
onMounted(() => {
  initialize();
  observer = new ResizeObserver(() => chart?.resize());
  if (element.value) observer.observe(element.value);
});
onBeforeUnmount(() => { observer?.disconnect(); destroy(); });
</script>

<template>
  <div class="min-w-0">
    <div
      class="relative"
      @wheel.passive="clearHover"
      @pointerdown="clearHover"
      @pointerleave="clearHover"
    >
      <div
        ref="element"
        class="h-80 min-w-0 w-full sm:h-[28rem]"
        role="img"
        :aria-label="`${chartLabel} ${period} K线，红涨绿跌，${timezone ? '时间为' + timezone : '按交易日期显示'}，可拖动和缩放查看历史`"
      />
      <div
        v-if="hoverHint"
        role="tooltip"
        class="pointer-events-none absolute z-10 w-max max-w-[min(24rem,45%)] rounded-md border bg-popover px-3 py-2 text-xs text-popover-foreground shadow-sm"
        :style="hintPosition"
      >
        {{ hoverHint }}
      </div>
    </div>
    <div
      v-if="fullMinuteWindow"
      class="mb-2 flex justify-end"
    >
      <Button
        size="sm"
        variant="ghost"
        @click="fitHistoryWindow"
      >
        查看完整24小时
      </Button>
    </div>
    <KronosForecastPanel
      v-if="dailyForecast"
      v-model:show-forecast="showForecast"
      :forecast="dailyForecast"
      :bars="dailyFuture"
      :accuracy="dailyForecast.accuracy"
      :price-precision="pricePrecision"
    />
  </div>
</template>
