<script setup lang="ts">
import InstrumentTable from '@/components/market-data/instrument-table/InstrumentTable.vue';
import InstrumentRow from '@/components/market-data/instrument-table/InstrumentRow.vue';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import { useMarket } from '@/composables/useMarket';
import { formatRank } from '@/utils/rank';
import { formatFixed, formatPercent, isFiniteNumber } from '@/utils/number';
import StockLink from '@/components/stocks/StockLink.vue';
import StockDetailDialog from '@/components/stocks/StockDetailDialog.vue';
import type { StockDetailContext } from '@/components/stocks/detail/types';
import PageHeader from '@/components/layout/PageHeader.vue';
import { exportExcel, type ExcelColumn } from '@/utils/excelExport';
import { forwardReturnColumns, useForwardReturns } from '@/composables/useForwardReturns';
import { parseDate } from '@internationalized/date';
import { useRoute } from 'vue-router';
import { useLazyResearchPreview } from '@/composables/useLazyResearchPreview';
import { etfRotationApi } from '@/api/etfRotation';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import AppDatePicker from '@/components/app/AppDatePicker.vue';
import BilingualEnum from '@/components/app/BilingualEnum.vue';
import BilingualLabel from '@/components/app/BilingualLabel.vue';
import IndicatorLabel from '@/components/app/IndicatorHelpLabel.vue';
import LoadingButton from '@/components/app/LoadingButton.vue';
import ResearchDataModeToggle from '@/components/research/ResearchDataModeToggle.vue';
import ResearchDataStatusBar from '@/components/research/ResearchDataStatusBar.vue';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import ETFRankHistoryChart from '@/components/etf-rotation/ETFRankHistoryChart.vue';
import { indicatorDescriptions as descriptions } from '@/components/etf-rotation/indicatorDescriptions';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { TableBody, TableCell, TableHeader, TableRow } from '@/components/ui/table';
import type {
  ETFAction,
  ETFChange,
  ETFMarket,
  ETFMarketRotationSnapshot,
  ETFMomentumSnapshot,
  ETFPreviewResponse,
  ETFPreviewStatusResponse,
  ETFRankingChanges,
  ETFRankingResponse,
  ETFState,
} from '@/types/etfRotation';
import { metricLabel } from '@/i18n/labels';
import { formatMarketCurrencyAmount } from '@/utils/marketCurrency';
import {
  chooseDefaultResearchDataMode,
  diffPreviewActionChanges,
  isPreviewCompleted,
  type ResearchDataMode,
} from '@/utils/researchPreview';
import { RefreshCcw } from 'lucide-vue-next';
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import { toast } from 'vue-sonner';

const items = shallowRef<ETFMomentumSnapshot[]>([]);
const candidates = ref<ETFMomentumSnapshot[]>([]);
const exits = ref<ETFMomentumSnapshot[]>([]);
const changes = ref<ETFRankingChanges | null>(null);
const marketSnapshot = ref<ETFMarketRotationSnapshot | null>(null);
const emptySummary = () => ({ tradeDate: '', universeSize: 0, dataReadyCount: 0, dataCoverage: 0,
  rankableSize: 0, rankableCoverage: 0, generatedAt: null as string | null, warnings: [] as string[] });
const summary = ref(emptySummary());
const selectedDate = ref('');
const availableDates = ref<string[]>([]);
const loading = ref(true);
const refreshing = ref(false);
const runLoading = ref(false);
const error = ref<ParsedApiError | null>(null);
const selected = ref<{ code: string; name: string; marketType: ETFMarket } | null>(null);
const detailContext = ref<StockDetailContext>({});
const route = useRoute();
const { market } = useMarket();
const rankingColumns = [
  { key: 'rank', label: 'rank', description: descriptions.rank },
  { key: 'name', label: 'etf', description: undefined },
  { key: 'state', label: 'state', description: descriptions.state },
  { key: 'trendDurationDays', label: 'trendDuration', description: descriptions.trendDuration },
  { key: 'compositeScore', label: 'composite', description: descriptions.composite },
  { key: 'momentumStrengthScore', label: 'momentum', description: descriptions.momentum },
  { key: 'trendQualityScore', label: 'trendQuality', description: descriptions.trendQuality },
  { key: 'relativeStrengthScore', label: 'relativeStrength', description: descriptions.relativeStrength },
  { key: 'action', label: 'action', description: descriptions.action },
  { key: 'ret5D', label: 'ret5D', description: descriptions.return },
  { key: 'ret20D', label: 'ret20D', description: descriptions.return },
  { key: 'rankChange1D', label: 'rankChange1D', description: descriptions.rankChange },
  { key: 'rankChange3D', label: 'rankChange3D', description: descriptions.rankChange },
  { key: 'rankChange5D', label: 'rankChange5D', description: descriptions.rankChange },
  ...forwardReturnColumns,
] as const;
type SortKey = typeof rankingColumns[number]['key'] | 'entryScore';
const sortKey = ref<SortKey>('compositeScore');
const sortDirection = ref<'asc' | 'desc'>('desc');
const dataMode = ref<ResearchDataMode>('official');
const modeChosenByUser = ref(false);
const { previewStatus, previewPayload, previewLoading, previewError, refreshPreviewStatus, loadPreview, resetPreview } =
  useLazyResearchPreview<ETFMarket, ETFPreviewStatusResponse, ETFPreviewResponse>(() => market.value, etfRotationApi);
const previewInfo = computed(() => previewPayload.value ?? previewStatus.value);
const officialLatest = shallowRef<ETFRankingResponse | null>(null);
const officialSelected = shallowRef<ETFRankingResponse | null>(null);
let generation = 0;
let datesGeneration = 0;
let latestDateTask: Promise<string | null | undefined> = Promise.resolve(undefined);
const rankHistoryRefreshKey = ref(0);

const previewAvailable = computed(() => previewStatus.value != null);
const showingPreview = computed(() => dataMode.value === 'preview' && !previewLoading.value && isPreviewCompleted(previewPayload.value?.status));
const showingStrategyBody = computed(() => dataMode.value === 'official' || showingPreview.value);
const { value: forwardReturn, error: forwardError, loading: forwardLoading, retry: retryForward, visibility: forwardVisibility, forExport: loadExportReturns } =
  useForwardReturns(items, market, () => summary.value.tradeDate, dataMode, () => sortKey.value.startsWith('forwardReturn'));
const sortedItems = computed(() => [...items.value].sort((a, b) => {
  const left = sortKey.value.startsWith('forwardReturn') ? forwardReturn(a.code, sortKey.value) : a[sortKey.value as keyof ETFMomentumSnapshot];
  const right = sortKey.value.startsWith('forwardReturn') ? forwardReturn(b.code, sortKey.value) : b[sortKey.value as keyof ETFMomentumSnapshot];
  if (left == null) return right == null ? a.code.localeCompare(b.code) : 1;
  if (right == null) return -1;
  const comparison = typeof left === 'string' || typeof right === 'string'
    ? String(left).localeCompare(String(right)) : Number(left) - Number(right);
  return (sortDirection.value === 'asc' ? comparison : -comparison) || a.code.localeCompare(b.code);
}));
function defaultSortDirection(key: SortKey) {
  return ['rank', 'name', 'state', 'action'].includes(key) ? 'asc' : 'desc';
}
const exporting = ref(false);
async function exportRanking() {
  if (exporting.value || loading.value || refreshing.value || previewLoading.value || forwardLoading.value || !sortedItems.value.length) return;
  exporting.value = true;
  try {
    await loadExportReturns(sortedItems.value);
    const columns: ExcelColumn[] = rankingColumns.flatMap(column => column.key === 'name'
      ? [{ label: metricLabel(column.label).zh }, { label: '代码' }]
      : [{ label: metricLabel(column.label).zh, format: column.key.startsWith('forwardReturn') || ['ret5D', 'ret20D'].includes(column.key)
        ? '+0.00%;-0.00%;0.00%' : column.key.endsWith('Score') ? '0.0' : '0' }]);
    const rows = sortedItems.value.map(item => rankingColumns.flatMap(column => {
      if (column.key === 'name') return [item.name, item.code];
      if (column.key.startsWith('forwardReturn')) return [forwardReturn(item.code, column.key)];
      return [item[column.key as keyof ETFMomentumSnapshot] as string | number | null];
    }));
    await exportExcel(`ETF轮动_${market.value}_${summary.value.tradeDate}_${dataMode.value}.xlsx`, 'ETF轮动', columns, rows);
  } catch {
    toast.error('Excel 导出失败，请重试');
  } finally {
    exporting.value = false;
  }
}

function toggleSort(key: SortKey) {
  sortDirection.value = sortKey.value === key
    ? (sortDirection.value === 'asc' ? 'desc' : 'asc') : defaultSortDirection(key);
  sortKey.value = key;
}
function selectSort(value: string) {
  sortKey.value = value as SortKey;
  sortDirection.value = defaultSortDirection(sortKey.value);
}
const changeGroups = computed(() => [
  { labelKey: 'newBuy' as const, items: changes.value?.newBuys ?? [], variant: 'success' as const, transition: 'action' as const },
  { labelKey: 'newExit' as const, items: changes.value?.newExits ?? [], variant: 'destructive' as const, transition: 'action' as const },
  { labelKey: 'newEmerging' as const, items: changes.value?.newEmerging ?? [], variant: 'info' as const, transition: 'state' as const },
  { labelKey: 'newCooling' as const, items: changes.value?.newCooling ?? [], variant: 'warning' as const, transition: 'state' as const },
]);
const previewChangeGroups = computed(() => {
  if (!officialLatest.value) return [];
  const diff = diffPreviewActionChanges(items.value, officialLatest.value.items);
  return [
    { labelKey: 'newBuy' as const, items: diff.newBuys, variant: 'success' as const },
    { labelKey: 'newExit' as const, items: diff.newExits, variant: 'destructive' as const },
    { labelKey: 'newEmerging' as const, items: diff.newEmerging, variant: 'info' as const },
    { labelKey: 'newCooling' as const, items: diff.newCooling, variant: 'warning' as const },
  ];
});
const previewHasChanges = computed(() => previewChangeGroups.value.some(group => group.items.length));
function pct(value: number | null | undefined, signed = true) { return formatPercent(value, { digits: 2, signed }); }
function stopPct(value: number | null | undefined) { return value == null ? '—' : `-${(value * 100).toFixed(1)}%`; }
function score(value: number | null | undefined) { return formatFixed(value, { digits: 1 }); }
function price(value: number | null) { return formatMarketCurrencyAmount(value, market.value); }
function rankChange(value: number | null) { return value == null ? '—' : `${value > 0 ? '+' : ''}${value}`; }
function scoreChange(value: number | null) { return value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(1)}`; }
function boolText(value: boolean | null) { return value == null ? '—' : value ? '通过' : '未通过'; }
function durationText(value: number | null | undefined) { return value == null ? '—' : String(value); }
function stateIcon(state: ETFState) { return ({ EMERGING: '🚀', STRONG: '🟢', TRENDING: '🔵', COOLING: '🟡', EXHAUSTED: '🔴', WEAK: '⚫', NEUTRAL: '⚪' })[state]; }
function stateVariant(state: ETFState): 'default' | 'success' | 'warning' | 'destructive' | 'info' | 'outline' {
  if (state === 'STRONG' || state === 'EMERGING') return 'destructive';
  if (state === 'TRENDING') return 'default';
  if (state === 'COOLING' || state === 'EXHAUSTED') return 'warning';
  return state === 'WEAK' ? 'outline' : 'info';
}
function actionVariant(action: ETFAction | null): 'default' | 'success' | 'warning' | 'destructive' | 'info' | 'outline' {
  if (action === 'BUY') return 'success'; if (action === 'HOLD') return 'default';
  if (action === 'EXIT') return 'destructive'; return 'outline';
}
function correlationText(item: ETFMomentumSnapshot) {
  const value = item.diagnostics?.correlation;
  if (value?.status !== 'ready' || !isFiniteNumber(value.maxWithUniverse)) return '相关性数据不足';
  return `最高相关性 ${formatPercent(value.maxWithUniverse, { digits: 0 })}`;
}
function changeTransition(change: ETFChange, transition: 'action' | 'state') {
  if (transition === 'action') return `${change.previousAction ?? 'NEW'} → ${change.currentAction}`;
  return `${change.previousState ?? 'NEW'} → ${change.currentState}`;
}
function vsOfficial(item: ETFMomentumSnapshot) {
  if (!showingPreview.value) return null;
  const baseline = officialLatest.value?.items.find(row => row.code === item.code);
  if (!baseline) return null;
  const scoreDelta = item.compositeScore != null && baseline.compositeScore != null
    ? item.compositeScore - baseline.compositeScore
    : null;
  const rankDelta = item.rank != null && baseline.rank != null ? baseline.rank - item.rank : null;
  return { scoreDelta, rankDelta, previousRank: baseline.rank };
}
function clearRanking() {
  summary.value = emptySummary();
  items.value = [];
  candidates.value = [];
  exits.value = [];
  changes.value = null;
  marketSnapshot.value = null;
}
function applyPreviewPayload(payload: ETFPreviewResponse | null) {
  if (!payload) {
    clearRanking();
    return;
  }
  summary.value = {
    tradeDate: payload.tradeDate,
    universeSize: payload.universeSize,
    dataReadyCount: payload.dataReadyCount ?? 0,
    dataCoverage: payload.dataCoverage,
    rankableSize: payload.rankableCount ?? payload.items.length,
    rankableCoverage: payload.rankableCoverage ?? 0,
    generatedAt: payload.previewTime,
    warnings: payload.warnings ?? [],
  };
  if (!isPreviewCompleted(payload.status)) {
    items.value = [];
    candidates.value = [];
    exits.value = [];
    changes.value = null;
    marketSnapshot.value = null;
    return;
  }
  items.value = payload.items;
  marketSnapshot.value = payload.marketSnapshot;
  candidates.value = payload.items.filter(item => item.isCandidate);
  exits.value = payload.items.filter(item => item.action === 'EXIT');
  changes.value = null;
}
function applyOfficialRanking(ranking: ETFRankingResponse) {
  Object.assign(summary.value, ranking);
  marketSnapshot.value = ranking.marketSnapshot;
  items.value = ranking.items;
  changes.value = ranking.changes ?? null;
  selectedDate.value = ranking.tradeDate;
  // Match the compatibility endpoint's candidate ordering and configured display limit.
  const ordered = [...ranking.items].sort((a, b) =>
    (a.candidateRank ?? Infinity) - (b.candidateRank ?? Infinity)
    || (b.compositeScore ?? -Infinity) - (a.compositeScore ?? -Infinity)
    || a.code.localeCompare(b.code));
  candidates.value = ordered.filter(item => item.action === 'BUY' || item.action === 'HOLD').slice(0, ranking.candidateLimit ?? 6);
  exits.value = ordered.filter(item => item.action === 'EXIT');
}
async function loadPreviewBaseline(current: number, requestedMarket: ETFMarket, refresh: boolean) {
  const latest = await latestDateTask;
  if (current !== generation || requestedMarket !== market.value || dataMode.value !== 'preview') return;
  // A successful empty calendar has no baseline. A failed calendar can still use the latest ranking endpoint.
  if (latest === null || (officialLatest.value && (!latest || officialLatest.value.tradeDate === latest))) return;
  officialLatest.value = null;
  if (refresh && selectedDate.value === latest) officialSelected.value = null;
  const cached = refresh ? null : officialSelected.value;
  const baseline = cached && cached.tradeDate === latest
    ? cached : await etfRotationApi.ranking(requestedMarket, latest).catch(() => null);
  if (current !== generation || requestedMarket !== market.value || dataMode.value !== 'preview') return;
  if (baseline && (!latest || baseline.tradeDate === latest)) {
    officialLatest.value = baseline;
    if (baseline.tradeDate === selectedDate.value) officialSelected.value = baseline;
  }
}
async function showPreview(refresh = false) {
  const current = generation;
  const requestedMarket = market.value;
  await loadPreview();
  if (current === generation && requestedMarket === market.value && dataMode.value === 'preview') {
    applyPreviewPayload(previewPayload.value);
    if (showingPreview.value) void loadPreviewBaseline(current, requestedMarket, refresh);
  }
}
async function load(refreshDates = false, options: { autoSelectMode?: boolean } = {}) {
  const current = ++generation;
  if (refreshDates) rankHistoryRefreshKey.value++;
  const requestedMarket = market.value;
  const requestedDate = selectedDate.value || undefined;
  const autoSelectMode = options.autoSelectMode === true;
  if (dataMode.value === 'official' && requestedDate && requestedDate !== summary.value.tradeDate) {
    clearRanking();
    loading.value = true;
  }
  refreshing.value = !loading.value;
  error.value = null;
  const auxiliary = refreshDates || !availableDates.value.length;
  const refreshVisiblePreview = refreshDates && dataMode.value === 'preview';
  // Auxiliaries update independently; a slow/failed preview must not block official data.
  if (auxiliary) {
    // Dates belong to the market and remain valid across mode switches.
    const datesRequest = ++datesGeneration;
    officialLatest.value = null;
    latestDateTask = etfRotationApi.dates(requestedMarket).then(result => {
      if (datesRequest !== datesGeneration || requestedMarket !== market.value) return undefined;
      availableDates.value = result.items;
      return result.latest ?? result.items[0] ?? null;
    }).catch(() => undefined);
  }
  const previewTask = auxiliary ? refreshPreviewStatus(refreshVisiblePreview) : Promise.resolve();
  try {
    if (refreshVisiblePreview) {
      // Refresh only the latest baseline, keeping the selected historical close independent.
      await previewTask;
      if (current === generation) await showPreview(true);
      return;
    }
    const ranking = await etfRotationApi.ranking(requestedMarket, requestedDate);
    if (current !== generation) return;
    officialSelected.value = ranking;
    void latestDateTask.then(latest => {
      if (current === generation && (ranking.tradeDate === latest || (!requestedDate && latest === undefined))) {
        officialLatest.value = ranking;
      }
    });
    selectedDate.value = ranking.tradeDate;
    if (dataMode.value === 'official') applyOfficialRanking(ranking);
    loading.value = false;
    refreshing.value = false;
    await previewTask;
    if (current !== generation) return;
    if (autoSelectMode && !modeChosenByUser.value) {
      dataMode.value = chooseDefaultResearchDataMode({
        officialTradeDate: ranking.tradeDate,
        officialGeneratedAt: ranking.generatedAt,
        previewAvailable: previewStatus.value != null,
        previewStatus: previewStatus.value?.status,
        previewTradeDate: previewStatus.value?.tradeDate,
        previewTime: previewStatus.value?.previewTime,
      });
    }
    if (dataMode.value === 'preview') await showPreview();
    else applyOfficialRanking(ranking);
  } catch (reason) {
    if (current === generation) {
      const parsed = getParsedApiError(reason);
      // No official snapshot yet — show empty ranking, not a hard error.
      error.value = parsed.status === 404 ? null : parsed;
      officialSelected.value = null;
      if (dataMode.value === 'preview') await showPreview();
      else clearRanking();
    }
  } finally {
    if (current === generation) {
      loading.value = false;
      refreshing.value = false;
    }
  }
}
function selectDataMode(mode: ResearchDataMode) {
  if (mode === dataMode.value) return;
  if (mode === 'preview' && !previewAvailable.value) return;
  modeChosenByUser.value = true;
  // A mode switch supersedes any pending history request, including errors and loading flags.
  generation++;
  dataMode.value = mode;
  loading.value = false;
  refreshing.value = false;
  error.value = null;
  clearRanking();
  if (mode === 'preview') {
    void showPreview();
    return;
  }
  if (officialSelected.value?.tradeDate === selectedDate.value) applyOfficialRanking(officialSelected.value);
  else void load(false, { autoSelectMode: false });
}
const detailInitialTab = ref<'overview' | 'etf'>('etf');
function openDetail(target: Pick<ETFMomentumSnapshot, 'code'> & { name?: string }, initialTab: 'overview' | 'etf' = 'etf') {
  detailInitialTab.value = initialTab;
  const item = items.value.find(row => row.code === target.code);
  selected.value = { code: target.code, name: target.name ?? item?.name ?? '', marketType: market.value };
  detailContext.value = {
    view: dataMode.value,
    tradeDate: dataMode.value === 'preview' ? item?.tradeDate ?? previewPayload.value?.tradeDate : selectedDate.value || undefined,
  };
}
async function runRotation() { runLoading.value = true; try { const result = await etfRotationApi.run(market.value); toast.success(`任务已提交：${result.taskId}`); }
  catch (err) { error.value = getParsedApiError(err); } finally { runLoading.value = false; } }
watch(market, () => {
  selectedDate.value = '';
  officialSelected.value = null;
  officialLatest.value = null;
  resetPreview();
  clearRanking();
  dataMode.value = 'official';
  loading.value = true;
  availableDates.value = [];
  selected.value = null;
  modeChosenByUser.value = false;
  void load(true, { autoSelectMode: true });
});

let entryDisposed = false;
onBeforeUnmount(() => { entryDisposed = true; generation++; datesGeneration++; });
onMounted(async () => {
  const symbol = typeof route?.query?.symbol === 'string' ? route.query.symbol : '';
  let date = '';
  try { if (typeof route?.query?.tradeDate === 'string') date = parseDate(route.query.tradeDate).toString(); } catch { /* Ignore invalid links. */ }
  const entryMarket = market.value;
  if (date) { selectedDate.value = date; dataMode.value = 'official'; modeChosenByUser.value = true; }
  const initialLoad = load(true, { autoSelectMode: !date });
  const entryGeneration = generation;
  await initialLoad;
  if (entryDisposed || generation !== entryGeneration || dataMode.value !== 'official') return;
  if (symbol && date && market.value === entryMarket && selectedDate.value === date) {
    await openDetail({ code: symbol });
  }
});
</script>

<template>
  <div class="min-w-0 space-y-4">
    <PageHeader
      variant="section"
      title="ETF 动量轮动"
      en="ETF Rotation"
      description="比较 ETF 的动量强弱、排名变化与轮动信号，结合市场环境观察策略表现。"
    >
      <template #actions>
        <ResearchDataModeToggle
          :mode="dataMode"
          :preview-available="previewAvailable"
          preview-hint="暂无预演"
          @update:mode="selectDataMode"
        />
        <AppDatePicker
          v-if="dataMode === 'official'"
          :model-value="selectedDate"
          label="交易日"
          :available-dates="availableDates"
          :clearable="false"
          :disabled="loading || refreshing"
          class="w-56"
          data-testid="etf-rotation-date"
          @update:model-value="value => { selectedDate = value; load(false, { autoSelectMode: false }); }"
        />
        <p
          v-else
          class="flex h-10 items-center text-sm text-muted-foreground"
          data-testid="etf-rotation-date-readonly"
        >
          今日 · {{ previewInfo?.tradeDate || '—' }}
        </p>
        <span
          data-testid="etf-rotation-trade-date"
          class="sr-only"
        >{{ summary.tradeDate }}</span>
        <Button
          variant="outline"
          class="h-10"
          data-testid="etf-rotation-refresh"
          :disabled="loading || refreshing"
          @click="load(true, { autoSelectMode: false })"
        >
          <RefreshCcw class="size-4" />刷新
        </Button>
        <LoadingButton
          v-if="dataMode === 'official'"
          class="h-10"
          data-testid="etf-rotation-run"
          :loading="runLoading"
          loading-text="提交中…"
          @click="runRotation"
        >
          手动运行
        </LoadingButton>
      </template>
    </PageHeader>
    <ResearchDataStatusBar
      :mode="dataMode"
      :trade-date="dataMode === 'preview' ? previewInfo?.tradeDate : summary.tradeDate"
      :data-as-of="previewInfo?.dataAsOf"
      :preview-time="previewInfo?.previewTime"
      :generated-at="dataMode === 'official' ? summary.generatedAt : previewInfo?.previewTime"
      :provider="previewInfo?.provider"
      :official-trade-date="officialLatest?.tradeDate"
      :preview-status="previewInfo?.status"
      :reason="previewInfo?.warnings?.join('；') || null"
    />
    <AppApiErrorAlert
      v-if="error"
      :error="error"
    />
    <AppApiErrorAlert
      v-if="dataMode === 'preview' && previewError"
      :error="previewError"
    />
    <p
      v-if="dataMode === 'preview' && previewLoading"
      role="status"
      class="text-sm text-muted-foreground"
    >
      正在加载盘中预演…
    </p>
    <div
      v-if="summary.warnings.length && showingStrategyBody"
      class="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-200"
      role="alert"
    >
      {{ summary.warnings.join('；') }}
    </div>
    <div
      v-if="loading || (dataMode === 'preview' && previewLoading)"
      class="grid gap-3 sm:grid-cols-4"
    >
      <Skeleton
        v-for="i in 4"
        :key="i"
        class="h-24"
      />
    </div>
    <div
      v-else
      class="relative space-y-4"
      :class="refreshing ? 'opacity-70' : ''"
    >
      <Card v-if="showingStrategyBody">
        <CardHeader>
          <CardTitle class="flex flex-wrap items-center gap-2">
            <IndicatorLabel
              label="marketRegime"
              :description="descriptions.regime"
            /><Badge :variant="marketSnapshot?.regime === 'RISK_ON' ? 'success' : marketSnapshot?.regime === 'RISK_OFF' ? 'destructive' : 'warning'">
              <BilingualEnum
                :value="marketSnapshot?.regime"
                size="badge"
              />
            </Badge>
          </CardTitle>
        </CardHeader>
        <CardContent class="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div class="rounded border p-3">
            <IndicatorLabel
              label="positive5dBreadth"
              :description="descriptions.breadth"
            /><strong class="mt-1 block">{{ pct(marketSnapshot?.positive5dBreadth, false) }}</strong>
          </div>
          <div class="rounded border p-3">
            <IndicatorLabel
              label="breadthAboveMa10"
              :description="descriptions.breadth"
            /><strong class="mt-1 block">{{ pct(marketSnapshot?.aboveMa10Breadth, false) }}</strong>
          </div>
          <div class="rounded border p-3">
            <IndicatorLabel
              label="benchmark"
              :description="descriptions.benchmark"
            /><strong class="mt-1 block break-words">{{ marketSnapshot?.benchmarkCode ?? '—' }}</strong>
          </div>
          <div class="rounded border p-3">
            <IndicatorLabel
              label="benchmarkTrend"
              :description="descriptions.benchmarkTrend"
            /><strong class="mt-1 block">{{ marketSnapshot?.benchmarkTrend ?? '—' }}</strong>
          </div>
        </CardContent>
      </Card>

      <Card v-if="showingStrategyBody">
        <CardHeader>
          <CardTitle><BilingualLabel label="currentCandidates" /></CardTitle>
          <CardDescription>当前买入 / 持有候选；采用 Top4 Entry、Top6 Hold、risk group 和 20 日相关性约束。</CardDescription>
        </CardHeader>
        <CardContent>
          <p
            v-if="!loading && !candidates.length"
            class="text-sm text-muted-foreground"
          >
            暂无当前候选
          </p>
          <div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
            <div
              v-for="item in candidates"
              :key="item.code"
              data-testid="rotation-candidate"
              class="min-w-0 rounded border p-3 text-left hover:bg-muted/50"
              tabindex="0"
              role="button"
              @keydown.enter.self.prevent="openDetail(item)"
              @keydown.space.self.prevent="openDetail(item)"
              @click="openDetail(item)"
            >
              <div class="flex items-center justify-between gap-2">
                <span>候选内 {{ formatRank(item.candidateRank, candidates.length) }} <StockLink
                  :code="item.code"
                  :name="item.name"
                  :market="market"
                  @select="openDetail(item, 'overview')"
                /></span><Badge :variant="actionVariant(item.action)">
                  <BilingualEnum
                    :value="item.action"
                    size="badge"
                  />
                </Badge>
              </div>
              <p class="mt-1 truncate text-xs text-muted-foreground">
                {{ item.riskGroup }}
              </p>
              <div class="mt-3 flex justify-between gap-2 text-sm">
                <span class="inline-flex items-baseline gap-1"><BilingualLabel
                  label="composite"
                  compact
                /> {{ score(item.compositeScore) }}</span><Badge :variant="stateVariant(item.state)">
                  {{ stateIcon(item.state) }}
                  <BilingualEnum
                    :value="item.state"
                    size="badge"
                  />
                </Badge>
              </div>
              <div
                v-if="vsOfficial(item)"
                class="mt-2 space-y-1 text-xs text-amber-700 dark:text-amber-300"
                data-testid="rotation-candidate-vs-official"
              >
                <p v-if="vsOfficial(item)?.scoreDelta != null">
                  {{ vsOfficial(item)!.scoreDelta! >= 0 ? '↑' : '↓' }} {{ scoreChange(vsOfficial(item)!.scoreDelta) }} vs 正式
                </p>
                <p v-if="vsOfficial(item)?.rankDelta != null">
                  排名 {{ formatRank(item.rank, summary.rankableSize) }}
                  <span v-if="vsOfficial(item)!.rankDelta"> {{ vsOfficial(item)!.rankDelta! > 0 ? '↑' : '↓' }} {{ Math.abs(vsOfficial(item)!.rankDelta!) }}</span>
                </p>
              </div>
              <div class="mt-2 text-xs">
                趋势 {{ boolText(item.absoluteTrendEligible) }} · 流动性 {{ boolText(item.liquidityEligible) }}
              </div><div class="mt-1 break-words text-xs">
                {{ correlationText(item) }} · Stop {{ stopPct(item.stopLossPct) }} · {{ price(item.suggestedStopPrice) }}
              </div>
            </div>
          </div>
        </CardContent>
      </Card>

      <Card
        v-if="showingPreview"
        data-testid="etf-preview-changes"
      >
        <CardHeader>
          <CardTitle><BilingualLabel label="previewChanges" /></CardTitle>
          <CardDescription>相对上次正式收盘结果的对比，不参与当前预演状态计算。</CardDescription>
        </CardHeader>
        <CardContent>
          <p
            v-if="!officialLatest"
            class="text-sm text-muted-foreground"
          >
            缺少正式收盘基线，暂不可比较
          </p>
          <p
            v-else-if="!previewHasChanges"
            class="text-sm text-muted-foreground"
          >
            暂无相对上次正式收盘的新变化
          </p>
          <div
            v-else
            class="grid gap-3 md:grid-cols-2 xl:grid-cols-4"
          >
            <section
              v-for="group in previewChangeGroups"
              :key="group.labelKey"
              class="rounded border p-3"
            >
              <h3 class="mb-2 flex items-center justify-between text-sm font-semibold">
                <BilingualLabel :label="group.labelKey" /> <Badge :variant="group.variant">
                  {{ group.items.length }}
                </Badge>
              </h3>
              <div
                v-for="change in group.items"
                :key="change.current.code"
                class="mb-2 block w-full rounded bg-muted/50 p-2 text-left text-xs hover:bg-muted"
                :data-testid="`etf-preview-change-${group.labelKey}`"
                tabindex="0"
                role="button"
                @keydown.enter.self.prevent="openDetail(change.current)"
                @keydown.space.self.prevent="openDetail(change.current)"
                @click="openDetail(change.current)"
              >
                <StockLink
                  :code="change.current.code"
                  :name="change.current.name"
                  :market="market"
                  @select="openDetail(change.current, 'overview')"
                />
              </div>
            </section>
          </div>
        </CardContent>
      </Card>

      <Card v-if="showingStrategyBody">
        <CardHeader>
          <CardTitle><BilingualLabel label="todaysExit" /></CardTitle>
          <CardDescription>所选交易日动作为退出的全部标的；此分区不受候选数量 limit 限制。</CardDescription>
        </CardHeader>
        <CardContent>
          <p
            v-if="!loading && !exits.length"
            class="text-sm text-muted-foreground"
          >
            今日无退出信号
          </p>
          <div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
            <div
              v-for="item in exits"
              :key="item.code"
              data-testid="rotation-exit"
              class="min-w-0 rounded border border-destructive/30 p-3 text-left hover:bg-muted/50"
              tabindex="0"
              role="button"
              @keydown.enter.self.prevent="openDetail(item)"
              @keydown.space.self.prevent="openDetail(item)"
              @click="openDetail(item)"
            >
              <div class="flex items-center justify-between gap-2">
                <StockLink
                  :code="item.code"
                  :name="item.name"
                  :market="market"
                  @select="openDetail(item, 'overview')"
                />
                <Badge variant="destructive">
                  <BilingualEnum
                    value="EXIT"
                    size="badge"
                  />
                </Badge>
              </div>

              <div class="mt-3 flex justify-between gap-2 text-sm">
                <span class="inline-flex items-baseline gap-1"><BilingualLabel
                  label="composite"
                  compact
                /> {{ score(item.compositeScore) }}</span>
                <Badge :variant="stateVariant(item.state)">
                  {{ stateIcon(item.state) }}
                  <BilingualEnum
                    :value="item.state"
                    size="badge"
                  />
                </Badge>
              </div>
            </div>
          </div>
        </CardContent>
      </Card>

      <Card v-if="dataMode === 'official' && showingStrategyBody">
        <CardHeader>
          <CardTitle><BilingualLabel label="todaysChanges" /></CardTitle>
          <CardDescription>相对 {{ changes?.previousTradeDate || '上一可用交易日' }} 的信号、状态和排名变化。</CardDescription>
        </CardHeader>
        <CardContent class="space-y-4">
          <div
            v-if="changes?.regimeChange"
            class="rounded border border-amber-300 bg-amber-50 p-3 text-sm dark:border-amber-800 dark:bg-amber-950/30"
            data-testid="etf-regime-change"
          >
            <strong>环境变化</strong>
            <span class="ml-2 inline-flex flex-wrap items-center gap-1">
              <BilingualEnum
                :value="changes.regimeChange.from"
                size="badge"
              /> → <BilingualEnum
                :value="changes.regimeChange.to"
                size="badge"
              />
            </span>
          </div>
          <div class="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
            <section
              v-for="group in changeGroups"
              :key="group.labelKey"
              class="rounded border p-3"
            >
              <h3 class="mb-2 flex items-center justify-between text-sm font-semibold">
                <BilingualLabel :label="group.labelKey" /> <Badge :variant="group.variant">
                  {{ group.items.length }}
                </Badge>
              </h3>
              <div class="space-y-2">
                <div
                  v-for="change in group.items"
                  :key="change.code"
                  class="block w-full rounded bg-muted/50 p-2 text-left text-xs hover:bg-muted"
                  :data-testid="`etf-change-${group.labelKey}`"
                  tabindex="0"
                  role="button"
                  @keydown.enter.self.prevent="openDetail(change)"
                  @keydown.space.self.prevent="openDetail(change)"
                  @click="openDetail(change)"
                >
                  <StockLink
                    :code="change.code"
                    :name="change.name"
                    :market="market"
                    @select="openDetail(change, 'overview')"
                  />
                  <span class="mt-1 block">{{ changeTransition(change, group.transition) }} · <BilingualLabel
                    label="composite"
                    compact
                  /> Δ {{ scoreChange(change.compositeScoreChange) }}</span>
                </div>
                <p
                  v-if="!group.items.length"
                  class="text-xs text-muted-foreground"
                >
                  无
                </p>
              </div>
            </section>
          </div>
          <section>
            <h3 class="mb-2 text-sm font-semibold">
              排名变动
            </h3>
            <div class="flex flex-wrap gap-2">
              <div
                v-for="change in changes?.rankMovers ?? []"
                :key="change.code"
                data-testid="etf-rank-mover"
                class="rounded border px-3 py-2 text-left text-xs hover:bg-muted/50"
                tabindex="0"
                role="button"
                @keydown.enter.self.prevent="openDetail(change)"
                @keydown.space.self.prevent="openDetail(change)"
                @click="openDetail(change)"
              >
                <StockLink
                  :code="change.code"
                  :name="change.name"
                  :market="market"
                  @select="openDetail(change, 'overview')"
                />
                <span class="ml-2">{{ formatRank(change.previousRank, changes?.previousRankTotal) }} → {{ formatRank(change.currentRank, summary.rankableSize) }} ({{ rankChange(change.rankChange) }})</span>
                <span class="ml-2 inline-flex items-baseline gap-1"><BilingualLabel
                  label="composite"
                  compact
                /> Δ {{ scoreChange(change.compositeScoreChange) }}</span>
              </div>
              <span
                v-if="!changes?.rankMovers?.length"
                class="text-xs text-muted-foreground"
              >无显著排名变化</span>
            </div>
          </section>
        </CardContent>
      </Card>

      <ETFRankHistoryChart
        v-if="!loading"
        :market="market"
        :as-of="dataMode === 'official' ? selectedDate || undefined : undefined"
        :include-preview="dataMode === 'preview'"
        :refresh-key="rankHistoryRefreshKey"
      />

      <Card v-if="showingStrategyBody">
        <CardHeader class="flex-row flex-wrap items-center justify-between gap-3">
          <div><CardTitle><BilingualLabel label="rotationRanking" /></CardTitle><CardDescription>比较核心得分、状态和 5D / 20D 收益；点击 ETF 查看完整指标。</CardDescription></div>
          <LoadingButton
            variant="outline"
            size="sm"
            :loading="exporting"
            loading-text="导出中…"
            :disabled="loading || refreshing || previewLoading || forwardLoading || !sortedItems.length"
            data-testid="etf-export-excel"
            @click="exportRanking"
          >
            导出 Excel
          </LoadingButton>
          <FieldSelect
            :model-value="sortKey"
            :options="[...rankingColumns.map(column => ({ value: column.key, label: metricLabel(column.label).zh })), { value: 'entryScore', label: metricLabel('entry').zh }]"
            aria-label="排名排序字段"
            class="w-44"
            trigger-class="h-8"
            @update:model-value="selectSort"
          />
        </CardHeader>
        <CardContent class="px-0">
          <p
            v-if="forwardLoading"
            class="sr-only"
            role="status"
          >
            未来收益率加载中…
          </p>
          <AppApiErrorAlert
            v-if="forwardError"
            :error="forwardError"
            action-label="重试收益率"
            @action="retryForward"
          />
          <InstrumentTable
            container-class="max-h-[680px] overflow-auto"
            data-testid="etf-ranking-scroll"
            tabindex="0"
            aria-label="ETF 排名，滚动查看全部指标"
          >
            <TableHeader class="sticky top-0 z-30 bg-background">
              <TableRow>
                <SortableTableHeader
                  v-for="column in rankingColumns"
                  :key="column.key"
                  :label="column.label"
                  :description="column.description"
                  :class="column.key === 'name' ? 'sticky left-0 z-20 min-w-48 bg-background' : ''"
                  :active="sortKey === column.key"
                  :direction="sortDirection"
                  @sort="toggleSort(column.key)"
                />
              </TableRow>
            </TableHeader><TableBody>
              <InstrumentRow
                v-for="item in sortedItems"
                :key="item.code"
                :symbol="item.code"
                :market="market"
                class="cursor-pointer focus-visible:bg-muted/80 focus-visible:outline-none"
                data-testid="etf-ranking-row"
                @visibility="forwardVisibility"
              >
                <TableCell>{{ formatRank(item.rank, summary.rankableSize) }}</TableCell>
                <TableCell
                  class="sticky left-0 z-10 min-w-48 max-w-60 bg-background"
                  data-column="name"
                >
                  <StockLink
                    :code="item.code"
                    :name="item.name"
                    :market="market"
                    research-label="轮动详情"
                    @select="openDetail(item, 'overview')"
                    @research="openDetail(item)"
                  />
                </TableCell>
                <TableCell>
                  <Badge :variant="stateVariant(item.state)">
                    {{ stateIcon(item.state) }}
                    <BilingualEnum
                      :value="item.state"
                      size="badge"
                    />
                  </Badge>
                </TableCell>
                <TableCell>{{ durationText(item.trendDurationDays) }}</TableCell>
                <TableCell class="font-bold text-primary">
                  {{ score(item.compositeScore) }}
                </TableCell>
                <TableCell>{{ score(item.momentumStrengthScore) }}</TableCell>
                <TableCell>{{ score(item.trendQualityScore) }}</TableCell>
                <TableCell>{{ score(item.relativeStrengthScore) }}</TableCell>
                <TableCell>
                  <Badge :variant="actionVariant(item.action)">
                    <BilingualEnum
                      :value="item.action"
                      size="badge"
                    />
                  </Badge>
                </TableCell>
                <TableCell
                  v-for="key in (['ret5D','ret20D'] as const)"
                  :key="key"
                >
                  {{ pct(item[key]) }}
                </TableCell>
                <TableCell
                  v-for="key in (['rankChange1D', 'rankChange3D', 'rankChange5D'] as const)"
                  :key="key"
                >
                  {{ rankChange(item[key]) }}
                </TableCell>
                <TableCell
                  v-for="column in forwardReturnColumns"
                  :key="column.key"
                  :data-column="column.key"
                >
                  {{ pct(forwardReturn(item.code, column.key)) }}
                </TableCell>
              </InstrumentRow>
            </TableBody>
          </InstrumentTable>
        </CardContent>
      </Card>
    </div>

    <StockDetailDialog
      :stock="selected"
      kind="research"
      :initial-tab="detailInitialTab"
      :context="detailContext"
      @update:open="open => { if (!open) selected = null; }"
    />
  </div>
</template>
