<script setup lang="ts">
import InstrumentTable from '@/components/market-data/instrument-table/InstrumentTable.vue';
import InstrumentRow from '@/components/market-data/instrument-table/InstrumentRow.vue';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import { useTableSort, sortField } from '@/composables/useTableSort';
import { useMarket } from '@/composables/useMarket';
import { formatFixed, formatPercent } from '@/utils/number';
import StockLink from '@/components/stocks/StockLink.vue';
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import { intradayConfirmationApi as api, type Snapshot, type Confirmation, type State, type Source } from '@/api/intradayConfirmation';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { useAuth } from '@/composables/useAuth';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import PageHeader from '@/components/layout/PageHeader.vue';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/ui/switch';
import { Badge } from '@/components/ui/badge';
import StockDetailDialog from '@/components/stocks/StockDetailDialog.vue';
import { TableHeader, TableBody, TableRow, TableCell } from '@/components/ui/table';
import AppPagination from '@/components/app/AppPagination.vue';
import { intradayLabel } from '@/i18n/labels';
import { Activity, ArrowUpRight, Clock3, RefreshCw, Search, ShieldAlert } from 'lucide-vue-next';
import { formatDateTime } from '@/utils/format';

const { currentUser } = useAuth();
const { market } = useMarket();
function alertState() {
  return { enabled: false, editable: false, busy: false, error: null as ParsedApiError | null };
}
const alerts = ref({ CN: alertState(), US: alertState() });
const alert = computed(() => alerts.value[market.value]);
const alertLabel = computed(() => `${market.value === 'CN' ? 'A 股' : '美股'}盘中提醒`);
async function syncAlerts(enabled?: boolean) {
  const target = market.value;
  const settings = alerts.value[target];
  if (settings.busy || (enabled !== undefined && (!settings.editable || settings.error))) return;
  settings.busy = true;
  settings.error = null;
  try {
    if (enabled === undefined) {
      const result = await api.alerts(target);
      settings.enabled = result.enabled;
      settings.editable = result.editable;
    } else {
      settings.enabled = (await api.setAlerts(target, enabled)).enabled;
    }
  } catch (cause) {
    settings.error = getParsedApiError(cause);
  } finally {
    settings.busy = false;
  }
}
watch(market, () => void syncAlerts(), { immediate: true });
const tradeDate = ref(''); const dates = ref<string[]>([]);
const datesLoading = ref(false); const datesError = shallowRef<ParsedApiError | null>(null);
const state = ref<State | ''>(''); const source = ref<Source | ''>('');
const result = shallowRef<Snapshot | null>(null); const selected = shallowRef<Confirmation | null>(null);
const hasCurrentObservation = computed(() => ['intraday_v2', 'intraday_v2_1', 'intraday_v2_2'].includes(result.value?.ruleVersion ?? ''));
const error = shallowRef<ParsedApiError | null>(null);
const loading = ref(false); const submitting = ref(false); const dialogOpen = ref(false); const taskId = ref('');
const search = ref(''); const page = ref(1); const currentFilter = ref('');
const filtered = computed(() => (result.value?.items ?? []).filter(row =>
  `${row.code} ${row.name}`.toLowerCase().includes(search.value.toLowerCase()) &&
  (!currentFilter.value || (row.currentStatus ?? 'LEGACY') === currentFilter.value)));
const observationOrder = ['ACTIVE', 'PENDING_CONFIRMATION', 'WAIT', 'WEAKENING', 'PENDING_FAILURE', 'RECOVERED', 'FAILED', 'UNAVAILABLE', 'PREOPEN'];
const table = useTableSort(() => filtered.value, (row, key) => {
  if (key === 'currentStatus') return observationOrder.indexOf(row.currentStatus ?? '') < 0 ? null : observationOrder.indexOf(row.currentStatus!);
  if (key === 'chaseRisk') return ['LOW', 'MEDIUM', 'HIGH'].indexOf(row.chaseRisk) < 0 ? null : ['LOW', 'MEDIUM', 'HIGH'].indexOf(row.chaseRisk);
  if (key === 'trend.impact') return ({ improving: 0, intact: 1, deteriorating: 2, broken: 3 } as Record<string, number>)[String(row.trend.impact)];
  return sortField(row, key);
});
const pageCount = computed(() => Math.max(1, Math.ceil(filtered.value.length / 15)));
const visibleRows = computed(() => table.sorted.slice((page.value - 1) * 15, page.value * 15));
watch([search, currentFilter, result, () => table.sortKey, () => table.direction], () => { page.value = 1; });
const cards = computed(() => [
  { label: '冻结候选', value: result.value?.summary.total ?? 0, note: result.value?.ruleVersion === 'intraday_v2_2' ? '四个正式来源 · 去重保留' : '三个正式来源 · 去重保留', icon: Activity },
  { label: '曾经确认', value: result.value?.summary.everConfirmed ?? result.value?.summary.confirmed ?? 0, note: '首次价格固定 · 追踪后续收益', icon: ArrowUpRight },
  { label: '当前有效', value: hasCurrentObservation.value ? result.value?.summary.active ?? 0 : '—', note: '最新评估仍满足确认条件', icon: Clock3 },
  { label: '需要关注', value: hasCurrentObservation.value ? result.value?.summary.attention ?? 0 : '—', note: '走弱 / 失效待确认 / 失效 / 数据不足', icon: ShieldAlert },
]);
function currentClass(row: Confirmation) {
  return row.currentStatus === 'ACTIVE' ? 'border-sky-500/30 bg-sky-500/10 text-sky-700 dark:text-sky-300' :
    ['FAILED', 'WEAKENING', 'PENDING_FAILURE'].includes(row.currentStatus ?? '') ? 'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300' : 'border-border bg-muted/40 text-muted-foreground';
}
let generation = 0; let datesGeneration = 0; let runGeneration = 0;
let controller: AbortController | undefined; let datesController: AbortController | undefined;
async function loadDates() {
  const token = ++datesGeneration;
  datesController?.abort(); datesController = new AbortController();
  datesLoading.value = true; datesError.value = null;
  try {
    const data = await api.dates(market.value, datesController.signal);
    if (token === datesGeneration) dates.value = data.dates;
  } catch (cause) { if (token === datesGeneration) datesError.value = getParsedApiError(cause); }
  finally { if (token === datesGeneration) datesLoading.value = false; }
}
function refresh() { void load(); void loadDates(); }
async function load() {
  const token = ++generation;
  controller?.abort(); controller = new AbortController();
  loading.value = true; error.value = null; result.value = null; selected.value = null; dialogOpen.value = false;
  try {
    const data = await api.read(market.value, state.value || undefined, source.value || undefined, tradeDate.value || undefined, controller.signal);
    if (token === generation) result.value = data;
  } catch (cause) { if (token === generation) error.value = getParsedApiError(cause); }
  finally { if (token === generation) loading.value = false; }
}
watch(market, () => {
  tradeDate.value = ''; dates.value = [];
  ++runGeneration; taskId.value = ''; submitting.value = false;
  refresh();
});
async function run() {
  if (tradeDate.value || submitting.value) return;
  const token = ++runGeneration;
  submitting.value = true; error.value = null; taskId.value = '';
  try { const task = await api.run(market.value); if (token === runGeneration) taskId.value = task.taskId; }
  catch (cause) { if (token === runGeneration) error.value = getParsedApiError(cause); }
  finally { if (token === runGeneration) submitting.value = false; }
}
function pct(value: unknown) { return formatPercent(value, { digits: 2, fallback: '—' }); }
function num(value: unknown) { return formatFixed(value, { fallback: '—' }); }
function stamp(value: unknown) { return typeof value === 'string' ? formatDateTime(value) : '—'; }
function show(row: Confirmation) { selected.value = row; dialogOpen.value = true; }
onMounted(refresh);
onBeforeUnmount(() => { ++generation; ++datesGeneration; ++runGeneration; controller?.abort(); datesController?.abort(); });
function forwardReturn(value: unknown) { return typeof value === 'number' && Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : ''; }
function returnClass(value: unknown) { return typeof value === 'number' && value > 0 ? 'text-market-up' : typeof value === 'number' && value < 0 ? 'text-market-down' : ''; }
const detailInitialTab = ref<'overview' | 'intraday'>('intraday');
</script>

<template>
  <div
    class="min-w-0 space-y-5"
    data-testid="intraday-confirmation-page"
  >
    <PageHeader
      variant="section"
      title="盘中确认"
      en="Intraday Confirmation"
      description="跟踪昨日精选与趋势候选，用今日价格结构确认强弱。"
    >
      <template #actions>
        <div class="mr-auto flex flex-col gap-1">
          <label class="inline-flex items-center gap-2 text-sm font-medium">
            <Switch
              data-testid="intraday-confirmation-alerts"
              :aria-label="alertLabel"
              :model-value="alert.enabled"
              :disabled="alert.busy || !alert.editable || !!alert.error"
              @update:model-value="syncAlerts"
            />
            {{ alertLabel }}
            <span
              aria-live="polite"
              class="text-xs font-normal text-muted-foreground"
            >
              <template v-if="alert.busy">同步中…</template>
              <template v-else-if="alert.error">设置未确认</template>
              <template v-else-if="!alert.editable">{{ alert.enabled ? '已开启' : '已关闭' }} · 仅管理员可修改</template>
            </span>
          </label>
          <span class="text-xs text-muted-foreground">
            首次确认与确认后失效 · 全站消息和 Telegram
          </span>
        </div>
        <Button
          variant="outline"
          :disabled="loading"
          @click="refresh"
        >
          <RefreshCw
            class="size-4"
            :class="loading ? 'animate-spin' : ''"
          />刷新快照
        </Button>
        <Button
          v-if="currentUser?.role === 'admin'"
          :disabled="submitting || !!tradeDate"
          @click="run"
        >
          运行当日确认任务
        </Button>
      </template>
    </PageHeader>
    <AppApiErrorAlert
      v-if="alert.error"
      :error="alert.error"
      action-label="重新读取提醒设置"
      @action="syncAlerts()"
    />
    <AppApiErrorAlert
      v-if="error"
      :error="error"
    />
    <div
      v-if="datesError"
      class="space-y-2"
    >
      <AppApiErrorAlert :error="datesError" /><Button
        variant="outline"
        @click="loadDates"
      >
        重试历史日期
      </Button>
    </div>
    <p
      v-if="taskId"
      class="rounded-lg border bg-muted/30 p-3 text-sm"
    >
      任务已提交：{{ taskId }}，请在任务中心查看。运行后刷新快照。
    </p>

    <section class="overflow-hidden rounded-xl border bg-card">
      <div class="flex flex-wrap items-center justify-between gap-3 border-b bg-muted/25 px-5 py-3">
        <div class="flex items-center gap-2 text-sm font-medium">
          <span class="size-2 rounded-full bg-sky-500" />{{ tradeDate ? `历史快照 ${tradeDate}` : '当日观察' }}<Badge variant="outline">
            {{ result?.status === 'not_frozen' ? '等待冻结' : ['intraday_v2_1', 'intraday_v2_2'].includes(result?.ruleVersion ?? '') ? '突破 / 温和回踩' : hasCurrentObservation ? '一分钟价格结构' : result ? '历史规则' : '等待快照' }}
          </Badge>
        </div>
        <span class="text-xs text-muted-foreground">{{ hasCurrentObservation ? '每 5 分钟评估 · 无自动交易' : '按保存时的规则展示' }}</span>
      </div>
      <div class="grid grid-cols-2 gap-px bg-border xl:grid-cols-4">
        <div
          v-for="card in cards"
          :key="card.label"
          class="space-y-3 bg-card p-5"
        >
          <div class="flex items-center justify-between text-sm text-muted-foreground">
            {{ card.label }}<component
              :is="card.icon"
              class="size-4"
            />
          </div>
          <p class="text-3xl font-semibold tracking-tight tabular-nums">
            {{ loading ? '—' : card.value }}
          </p>
          <p class="text-xs leading-relaxed text-muted-foreground">
            {{ card.note }}
          </p>
        </div>
      </div>
    </section>
    <section class="min-w-0 overflow-hidden rounded-xl border bg-card">
      <div class="flex flex-wrap items-end gap-3 border-b p-4">
        <FieldSelect
          :model-value="tradeDate"
          :options="[{ value: '', label: '当日' }, ...dates.map(value => ({ value, label: value }))]"
          label="交易日"
          aria-label="交易日"
          data-testid="intraday-date-selector"
          class="w-40"
          trigger-class="h-9"
          @update:model-value="tradeDate = $event"
          @change="load()"
        />
        <FieldSelect
          :model-value="state"
          :options="[{ value: '', label: '全部状态' }, { value: 'CONFIRMED', label: '曾经确认且未失效' }, { value: 'WAIT', label: '等待确认' }, { value: 'FAILED', label: '结构失效' }]"
          label="历史状态"
          aria-label="状态"
          class="w-44"
          trigger-class="h-9"
          @update:model-value="state = $event as State | ''"
          @change="load()"
        />
        <FieldSelect
          :model-value="source"
          :options="[{ value: '', label: '全部来源' }, { value: 'confluence', label: '共振精选' }, { value: 'trend', label: '趋势前30' }, { value: 'etf', label: '轮动前5' }, ...(result?.ruleVersion === 'intraday_v2_2' ? [{ value: 'opportunities', label: '买点前40' }] : []), ...(!hasCurrentObservation ? [{ value: 'quant', label: '量化（历史）' }] : [])]"
          label="候选来源"
          aria-label="候选来源"
          class="w-40"
          trigger-class="h-9"
          @update:model-value="source = $event as Source | ''"
          @change="load()"
        />
        <FieldSelect
          v-model="currentFilter"
          :options="[{ value: '', label: '全部观察' }, ...['ACTIVE', 'PENDING_CONFIRMATION', 'WAIT', 'WEAKENING', 'PENDING_FAILURE', 'RECOVERED', 'FAILED', 'UNAVAILABLE', 'PENDING'].map(value => ({ value, label: intradayLabel(value) }))]"
          label="当前观察"
          aria-label="当前观察"
          class="w-44"
          trigger-class="h-9"
        />
        <label class="relative ml-auto min-w-40 flex-1 xl:max-w-56"><Search class="absolute top-2.5 left-3 size-4 text-muted-foreground" /><input
          v-model="search"
          aria-label="搜索候选"
          placeholder="搜索名称或代码"
          class="h-9 w-full rounded-md border border-input bg-background pr-3 pl-9 text-sm"
        ></label>
      </div>
      <div
        v-if="loading"
        role="status"
        class="space-y-3 p-6"
      >
        <div
          v-for="n in 5"
          :key="n"
          class="h-12 animate-pulse rounded bg-muted"
        /><p class="text-center text-sm text-muted-foreground">
          读取已计算快照…
        </p>
      </div>
      <template v-else-if="result">
        <div class="flex flex-wrap items-center justify-between gap-2 px-4 py-3 text-xs text-muted-foreground">
          <span>候选日 {{ result.candidateTradeDate ?? '—' }} → 确认日 {{ result.tradeDate }} · {{ filtered.length }} 个标的</span>
          <span>更新 {{ stamp(result.generatedAt) }}<span v-if="datesLoading"> · 读取历史日期…</span></span>
        </div>
        <div class="max-w-full overflow-x-auto">
          <InstrumentTable class="min-w-[1180px] text-sm">
            <TableHeader class="bg-muted/30">
              <TableRow>
                <SortableTableHeader
                  class="instrument-column w-44 pl-4"
                  label="证券 / 来源"
                  description="按证券名称排序"
                  v-bind="table.header('name')"
                /><SortableTableHeader
                  label="当前观察 / 历史"
                  description="按当前观察状态排序"
                  v-bind="table.header('currentStatus')"
                /><SortableTableHeader
                  align="right"
                  class="text-right"
                  label="确认分"
                  v-bind="table.header('confirmationScore')"
                />
                <SortableTableHeader
                  align="right"
                  class="text-right"
                  label="最新价 / 日内"
                  description="按开盘至今收益排序"
                  v-bind="table.header('metrics.intradayReturn')"
                /><SortableTableHeader
                  align="right"
                  class="text-right"
                  label="相对大盘"
                  v-bind="table.header('metrics.relativeToMarket')"
                /><SortableTableHeader
                  align="right"
                  class="text-right"
                  label="距全天均价"
                  v-bind="table.header('metrics.sessionMeanDistancePct')"
                />
                <SortableTableHeader
                  label="追高风险"
                  v-bind="table.header('chaseRisk')"
                /><SortableTableHeader
                  label="趋势辅助"
                  v-bind="table.header('trend.impact')"
                /><SortableTableHeader
                  align="right"
                  class="text-right"
                  label="量比≈"
                  v-bind="table.header('metrics.volumeRatio')"
                />
                <SortableTableHeader
                  v-for="days in [3, 5, 10]"
                  :key="days"
                  align="right"
                  class="text-right"
                  :label="`${days}日收益`"
                  v-bind="table.header('return' + days + 'D')"
                />
              </TableRow>
            </TableHeader>
            <TableBody>
              <InstrumentRow
                v-for="row in visibleRows"
                :key="row.code"
                :symbol="row.code"
                :market="market"
                class="cursor-pointer hover:bg-muted/40"
              >
                <TableCell class="instrument-column space-y-2 py-4 pl-4">
                  <StockLink
                    :code="row.code"
                    :name="row.name"
                    :market="market"
                    research-label="确认证据"
                    @select="detailInitialTab = 'overview'; show(row)"
                    @research="detailInitialTab = 'intraday'; show(row)"
                  />
                  <div class="flex flex-wrap gap-1">
                    <Badge
                      v-for="origin in row.candidateSources?.length ? row.candidateSources : [row.candidateSource]"
                      :key="origin"
                      variant="outline"
                      class="px-1.5 text-[10px] font-normal"
                    >
                      {{ intradayLabel(origin) }}
                    </Badge><Badge
                      v-if="row.instrumentType === 'ETF'"
                      variant="secondary"
                      class="text-[10px]"
                    >
                      基金
                    </Badge>
                  </div>
                </TableCell>
                <TableCell>
                  <span
                    class="inline-flex rounded-md border px-2 py-1 text-xs font-medium"
                    :class="currentClass(row)"
                  >{{ intradayLabel(row.currentStatus ?? 'LEGACY') }}</span><p class="mt-1.5 text-xs text-muted-foreground">
                    {{ row.firstConfirmedAt || row.state === 'CONFIRMED' ? '曾经确认' : intradayLabel(row.state) }}<span v-if="row.firstConfirmedAt"> · {{ stamp(row.firstConfirmedAt).split(' ').at(-1) }}</span>
                  </p>
                </TableCell>
                <TableCell class="text-right tabular-nums">
                  <span class="text-base font-semibold">{{ row.confirmationScore == null ? '—' : row.confirmationScore.toFixed(1) }}</span><p class="text-[10px] text-muted-foreground">
                    有效权重 {{ row.availableScoreWeight ?? 0 }}/100
                  </p>
                </TableCell>
                <TableCell class="text-right tabular-nums">
                  <span>{{ num(row.metrics.price) }}</span><p
                    class="text-xs"
                    :class="returnClass(row.metrics.intradayReturn)"
                  >
                    {{ pct(row.metrics.intradayReturn) }}
                  </p>
                  <p class="text-[10px] text-muted-foreground">
                    {{ stamp(row.metrics.quoteTime).split(' ').at(-1) }}
                  </p>
                </TableCell>
                <TableCell
                  class="text-right tabular-nums"
                  :class="returnClass(row.metrics.relativeToMarket)"
                >
                  {{ row.metrics.marketBenchmarkSelf ? '基准自身' : pct(row.metrics.relativeToMarket) }}
                </TableCell>
                <TableCell class="text-right tabular-nums">
                  {{ pct(row.metrics.sessionMeanDistancePct) }}
                </TableCell>
                <TableCell :class="row.chaseRisk === 'HIGH' ? 'font-medium text-amber-700 dark:text-amber-300' : 'text-muted-foreground'">
                  {{ intradayLabel(row.chaseRisk) }}
                </TableCell>
                <TableCell class="text-xs text-muted-foreground">
                  {{ intradayLabel(row.trend.impact ?? 'unavailable') }}
                </TableCell>
                <TableCell class="text-right text-muted-foreground tabular-nums">
                  {{ num(row.metrics.volumeRatio) }}<span v-if="typeof row.metrics.volumeRatio === 'number'">倍</span>
                </TableCell>
                <TableCell
                  v-for="[label, value] in [['3d', row.return3D], ['5d', row.return5D], ['10d', row.return10D]]"
                  :key="String(label)"
                  :data-testid="`intraday-return-${label}`"
                  class="text-right tabular-nums"
                  :class="returnClass(value)"
                >
                  {{ forwardReturn(value) }}
                </TableCell>
              </InstrumentRow>
              <TableRow v-if="!visibleRows.length">
                <TableCell
                  :colspan="12"
                  class="py-16 text-center text-muted-foreground"
                >
                  <Search class="mx-auto mb-3 size-6 opacity-40" /><p>{{ result.status === 'not_frozen' ? '该交易日尚无冻结池。开盘后不会根据涨幅补建候选。' : '没有符合筛选条件的候选' }}</p>
                </TableCell>
              </TableRow>
            </TableBody>
          </InstrumentTable>
        </div>
        <div class="flex flex-wrap items-center justify-between gap-3 border-t px-4 py-3">
          <p class="text-xs text-muted-foreground">
            点击证券查看行情，点击行展开 K 线
          </p><AppPagination
            :current-page="page"
            :total-pages="pageCount"
            @page-change="page = $event"
          />
        </div>
      </template>
    </section>
    <div
      v-if="result"
      class="grid gap-4 text-xs leading-relaxed text-muted-foreground lg:grid-cols-2"
    >
      <div class="space-y-1">
        <p class="font-medium text-foreground">
          如何阅读
        </p><p>“曾经确认”记录历史事件，“当前观察”表示最新评估；两者独立。高追高风险不撤销确认。</p><p>走强待确认：已满足走强条件，等待连续评估；失效待确认：已触发失效条件，等待连续评估。</p><p>行情以各证券数据时间为准，Yahoo 可能延迟。缺失数据不按零值处理。</p><p>{{ result.rulesNote }}</p>
      </div>
      <div class="space-y-1">
        <p class="font-medium text-foreground">
          后续表现
        </p><p>3 / 5 / 10 日收益从首次确认价格起算，确认日不计入；未到期或复权基准不足时留空。</p><p>冻结于 {{ stamp(result.frozenAt) }}。量比为近似值，仅作低权重辅助。</p><p
          v-for="warning in result.warnings"
          :key="warning"
          class="text-amber-700 dark:text-amber-300"
        >
          {{ warning }}
        </p>
      </div>
    </div>
    <StockDetailDialog
      v-model:open="dialogOpen"
      :stock="selected ? { code: selected.code, name: selected.name, marketType: market } : null"
      kind="research"
      :initial-tab="detailInitialTab"
      :context="{ tradeDate: result?.tradeDate }"
    />
  </div>
</template>
