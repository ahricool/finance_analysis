<script setup lang="ts">
import InstrumentTable from '@/components/market-data/instrument-table/InstrumentTable.vue';
import InstrumentRow from '@/components/market-data/instrument-table/InstrumentRow.vue';
import StockLink from '@/components/stocks/StockLink.vue';
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { RouterLink } from 'vue-router';
import { optionsIntelligenceApi, type OptionMetrics, type OptionsView } from '@/api/optionsIntelligence';
import { tasksApi } from '@/api/tasks';
import { isRunBusy, runStatusLabel } from '@/components/tasks/taskPresentation';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { useAuthStore } from '@/stores/authStore';
import OptionsDataControls from '@/components/options-intelligence/OptionsDataControls.vue';
import OptionHelp from '@/components/options-intelligence/OptionHelp.vue';
import { optionHelp } from '@/components/options-intelligence/help';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import PageHeader from '@/components/layout/PageHeader.vue';
import { Input } from '@/components/ui/input';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import LoadingButton from '@/components/app/LoadingButton.vue';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import StockDetailDialog, { type StockDetailRecord } from '@/components/stocks/StockDetailDialog.vue';
import { TableBody, TableCell, TableHeader, TableRow } from '@/components/ui/table';
import { formatDateTimeInDisplayTimezone } from '@/utils/format';
import { formatSecurityLabel } from '@/utils/security';
import { eventLabels, formatOptionNumber as num, formatOptionPct as pct } from '@/components/options-intelligence/labels';

const auth = useAuthStore();
const columns = [
  { key: 'symbol', label: '股票' },
  { key: 'underlyingPrice', label: '股价 ($)' },
  { key: 'bearishDemand', label: '看跌保护需求' },
  { key: 'unusualActivity', label: '异常活动' },
  { key: 'liquidityRisk', label: '流动性风险' },
  { key: 'skew30D', label: '25Δ Skew' },
  { key: 'putCallVolumeRatio', label: 'Put/Call Volume' },
  { key: 'topEvent', label: '主要异常' },
  { key: 'evidenceGrade', label: '证据' },
  { key: 'observedAt', label: '更新时间' },
] as const;
type SortKey = typeof columns[number]['key'];

const items = ref<OptionMetrics[]>([]), query = ref(''), eventType = ref('');
const sortKey = ref<SortKey>('unusualActivity'), sortDirection = ref<'asc' | 'desc'>('desc');
const loading = ref(false), running = ref(false), error = ref<ParsedApiError | null>(null), selected = ref<StockDetailRecord | null>(null);
const pending = ref(''), taskMessage = ref('');
const mode = ref<OptionsView>('official'), requestedDate = ref(''), selectedDate = ref('');
const dates = ref<string[]>([]), reason = ref<string | null>(null);
const failedCount = ref(0), failureSource = ref<string | null>(null);
const taskSummary = ref<{ failedCount: number; totalCount: number } | null>(null);
let generation = 0;
let disposed = false;
let pollTimer: ReturnType<typeof setTimeout> | undefined;

function eventText(row: OptionMetrics) {
  if (row.refreshStatus === 'failed') return '刷新失败，显示上次预演';
  if (row.status === 'failed') return '采集失败';
  if (row.topEvent) return eventLabels[row.topEvent.eventType] ?? row.topEvent.eventType;
  if (row.status === 'not_scanned') return mode.value === 'preview' ? '本轮预演尚未采集' : '无正式快照／未确认执行结果';
  return '无满足规则的异常';
}

function sortValue(row: OptionMetrics, key: SortKey) {
  if (key === 'bearishDemand' || key === 'unusualActivity' || key === 'liquidityRisk') return row.scores?.[key].value;
  if (key === 'topEvent') return eventText(row);
  if (key === 'observedAt') return row.observedAt ? Date.parse(row.observedAt) : null;
  if (key === 'evidenceGrade') return row.evidenceGrade === 'N/A' ? null : row.evidenceGrade;
  return row[key];
}

function defaultSortDirection(key: SortKey) {
  return ['symbol', 'topEvent', 'evidenceGrade'].includes(key) ? 'asc' : 'desc';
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

const filtered = computed(() => items.value.filter(r =>
  formatSecurityLabel(r.symbol, r.name).toLowerCase().includes(query.value.trim().toLowerCase()) &&
  (!eventType.value || r.eventTypes?.includes(eventType.value))).sort((a, b) => {
    const left = sortValue(a, sortKey.value), right = sortValue(b, sortKey.value);
    const missing = (value: typeof left) => value == null || value === '' || (typeof value === 'number' && !Number.isFinite(value));
    const tie = a.symbol.localeCompare(b.symbol);
    if (missing(left)) return missing(right) ? tie : 1;
    if (missing(right)) return -1;
    const comparison = typeof left === 'string' || typeof right === 'string'
      ? String(left).localeCompare(String(right), 'zh-CN') : Number(left) - Number(right);
    return (sortDirection.value === 'asc' ? comparison : -comparison) || tie;
  }));

const readyCount = computed(() => items.value.filter(r => r.status === 'ready' || r.status === 'warming_up').length);
const anomalyStockCount = computed(() => items.value.filter(r => (r.eventTypes?.length ?? 0) > 0 || r.topEvent != null).length);

async function load() {
  const version = ++generation;
  loading.value = true;
  error.value = null;
  reason.value = null;
  try {
    const response = await optionsIntelligenceApi.scan({
      view: mode.value,
      tradeDate: mode.value === 'official' ? requestedDate.value || undefined : undefined,
    });
    if (version !== generation) return;
    items.value = response.items;
    dates.value = response.availableDates ?? [];
    selectedDate.value = response.tradeDate ?? '';
    reason.value = response.reason ?? null;
    failedCount.value = response.failedCount ?? 0;
    failureSource.value = response.failureSource ?? null;
    taskSummary.value = response.latestTaskSummary ?? null;
  } catch (e) {
    if (version === generation) error.value = getParsedApiError(e);
  } finally {
    if (version === generation) loading.value = false;
  }
}

async function pollTask(id: string) {
  try {
    const task = await tasksApi.getTaskRunDetail(id);
    if (disposed || pending.value !== id) return;
    if (!isRunBusy(task.status)) {
      running.value = false;
      taskMessage.value = [runStatusLabel(task.status), task.message].filter(Boolean).join('：');
      await load();
      return;
    }
    pollTimer = setTimeout(() => { void pollTask(id); }, 3000);
  } catch {
    if (disposed || pending.value !== id) return;
    running.value = false;
    taskMessage.value = '暂时无法获取任务状态，请在任务中心查看。';
  }
}

async function run() {
  if (running.value) return;
  const view = mode.value;
  running.value = true;
  pending.value = '';
  taskMessage.value = '';
  error.value = null;
  try {
    // The scheduled preview route creates the pending record before queueing,
    // so the task can be tracked even while the worker has not started it.
    const res = view === 'preview'
      ? await tasksApi.runScheduledTask('options_intelligence_intraday')
      : await optionsIntelligenceApi.run(view);
    if (disposed) return;
    pending.value = res.taskId;
    void pollTask(res.taskId);
  } catch (e) {
    if (disposed) return;
    running.value = false;
    error.value = getParsedApiError(e);
  }
}

function open(row: OptionMetrics) {
  selected.value = {
    id: 0,
    code: row.symbol,
    name: row.name ?? null,
    marketType: 'US',
    createdAt: '',
    updatedAt: row.observedAt ?? '',
  };
}

watch([mode, requestedDate], () => {
  selected.value = null;
  items.value = [];
  failedCount.value = 0;
  failureSource.value = null;
  taskSummary.value = null;
  void load();
}, { immediate: true });

onBeforeUnmount(() => {
  disposed = true;
  generation++;
  clearTimeout(pollTimer);
});

const detailInitialTab = ref<'overview' | 'options'>('options');
</script>

<template>
  <div
    class="min-w-0 space-y-5"
    data-testid="options-scanner"
  >
    <PageHeader
      variant="section"
      title="期权情报"
      en="Options Intelligence"
      description="Nasdaq-100 与美股自选的期权异常、保护需求和流动性研究；盘中每2小时自动扫描，管理员可手动触发。"
    >
      <template #actions>
        <OptionsDataControls
          :mode="mode"
          :date="selectedDate"
          :dates="dates"
          @update:mode="mode = $event"
          @update:date="requestedDate = $event"
        />
        <LoadingButton
          :loading="loading"
          variant="outline"
          @click="load"
        >
          刷新列表
        </LoadingButton>
        <LoadingButton
          v-if="auth.currentUser?.role === 'admin'"
          :loading="running"
          @click="run"
        >
          {{ mode === 'preview' ? '手动扫描预演' : '运行正式扫描' }}
        </LoadingButton>
      </template>
    </PageHeader>

    <AppApiErrorAlert
      v-if="error"
      :error="error"
      @dismiss="error = null"
    />

    <div
      v-if="items.length || failedCount || taskSummary || pending"
      class="flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-card/70 px-4 py-3 text-xs text-muted-foreground"
    >
      <div class="flex flex-wrap items-center gap-x-4 gap-y-1">
        <span>监控池 <strong class="font-mono text-foreground">{{ items.length }}</strong> 只</span>
        <span>已采集 <strong class="font-mono text-foreground">{{ readyCount }}</strong> 只</span>
        <span>触发异常 <strong class="font-mono text-amber-600 dark:text-amber-400">{{ anomalyStockCount }}</strong> 只</span>
        <span v-if="failedCount || failureSource">
          已记录采集失败 {{ failedCount }} 只。{{ failureSource }}
        </span>
        <span v-if="taskSummary">
          最近正式任务（TaskRecord，整轮范围）：失败 {{ taskSummary.failedCount }} / 计划 {{ taskSummary.totalCount }} 只；逐股明细可能被截断。
        </span>
      </div>
      <p
        v-if="pending"
        class="text-xs text-foreground"
      >
        已提交任务 <RouterLink
          class="font-mono underline"
          to="/tasks/runs"
        >
          {{ pending }}
        </RouterLink>；{{ running ? '正在后台扫描并自动刷新…' : taskMessage }}
      </p>
    </div>

    <div class="grid items-end gap-3 rounded-xl border bg-card/50 p-3.5 sm:grid-cols-3">
      <div>
        <label
          for="options-search"
          class="mb-2 block text-xs font-medium text-muted-foreground"
        >股票搜索</label>
        <Input
          id="options-search"
          v-model="query"
          placeholder="股票代码 / 名称…"
        />
      </div>
      <FieldSelect
        :model-value="sortKey"
        label="排序字段"
        :options="columns.map(column => ({ value: column.key, label: column.label }))"
        @update:model-value="selectSort"
      />
      <FieldSelect
        v-model="eventType"
        label="异常类型"
        :options="[{ value: '', label: '全部' }, ...Object.entries(eventLabels).map(([value, label]) => ({ value, label }))]"
      />
    </div>

    <div class="overflow-x-auto rounded-xl border bg-card">
      <InstrumentTable>
        <TableHeader>
          <TableRow class="bg-muted/30">
            <SortableTableHeader
              v-for="column in columns"
              :key="column.key"
              :label="column.label"
              :description="optionHelp[column.label]"
              :active="sortKey === column.key"
              :direction="sortDirection"
              :class="{ 'instrument-column': column.key === 'symbol' }"
              @sort="toggleSort(column.key)"
            />
          </TableRow>
        </TableHeader>
        <TableBody>
          <InstrumentRow
            v-for="r in filtered"
            :key="r.symbol"
            :symbol="r.symbol"
            market="US"
            class="cursor-pointer transition-colors hover:bg-muted/40"
          >
            <TableCell class="instrument-column">
              <StockLink
                :code="r.symbol"
                :name="r.name"
                market="US"
                research-label="期权详情"
                @select="detailInitialTab = 'overview'; open(r)"
                @research="detailInitialTab = 'options'; open(r)"
              />
            </TableCell>
            <TableCell class="font-mono tabular-nums">
              {{ num(r.underlyingPrice) }}
            </TableCell>
            <TableCell
              class="font-mono tabular-nums text-red-600 dark:text-red-400"
              :class="{ 'bg-red-500/10 font-bold': (r.scores?.bearishDemand.value ?? 0) >= 80 }"
            >
              {{ num(r.scores?.bearishDemand.value, 1) }}
            </TableCell>
            <TableCell
              class="font-mono tabular-nums text-amber-600 dark:text-amber-400"
              :class="{ 'bg-amber-500/10 font-bold': (r.scores?.unusualActivity.value ?? 0) >= 80 }"
            >
              {{ num(r.scores?.unusualActivity.value, 1) }}
            </TableCell>
            <TableCell
              class="font-mono tabular-nums text-orange-600 dark:text-orange-400"
              :class="{ 'bg-orange-500/10 font-bold': (r.scores?.liquidityRisk.value ?? 0) >= 80 }"
            >
              {{ num(r.scores?.liquidityRisk.value, 1) }}
            </TableCell>
            <TableCell class="font-mono tabular-nums">
              {{ pct(r.skew30D) }}
            </TableCell>
            <TableCell class="font-mono tabular-nums">
              {{ num(r.putCallVolumeRatio) }}
            </TableCell>
            <TableCell>
              <template v-if="r.refreshStatus === 'failed'">
                <span class="text-amber-600 dark:text-amber-400">刷新失败，显示上次预演</span>
                <p class="text-xs text-muted-foreground">
                  {{ r.refreshReason }}
                </p>
              </template>
              <template v-else-if="r.status === 'failed'">
                <span class="text-destructive">采集失败</span>
                <p class="text-xs text-muted-foreground">
                  {{ r.limitations[0] }}
                </p>
              </template>
              <template v-else>
                <span :class="r.topEvent ? 'font-medium text-foreground' : 'text-muted-foreground'">
                  {{ eventText(r) }}
                </span>
              </template>
            </TableCell>
            <TableCell>
              <span class="inline-flex items-center rounded-md border bg-muted/40 px-1.5 py-0.5 font-mono text-xs">
                {{ r.evidenceGrade ?? 'N/A' }}
              </span>
              <p
                v-if="r.status === 'warming_up'"
                class="mt-0.5 text-[11px] text-muted-foreground"
              >
                预热 {{ r.historyDays }}D
              </p>
            </TableCell>
            <TableCell class="font-mono text-xs text-muted-foreground">
              {{ formatDateTimeInDisplayTimezone(r.observedAt) }}
            </TableCell>
          </InstrumentRow>
        </TableBody>
      </InstrumentTable>
      <p
        v-if="!filtered.length"
        class="p-6 text-center text-sm text-muted-foreground"
      >
        {{ loading && !items.length ? '正在加载期权扫描结果…' : (reason || '暂无符合筛选的股票') }}
      </p>
    </div>

    <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
      <p>
        三个评分互相独立，不相加。高看跌需求不代表下跌概率或真实净空头。N/A 表示缺少评分所需证据。监控范围：数据库维护的当前 Nasdaq-100 成分股与您的美股自选。历史按当前可见范围过滤；盘中预演为临时研究，正式数据按交易日保存。
      </p>
      <p class="shrink-0">
        <OptionHelp
          label="链覆盖与样本限制"
          compact
        /> · 点击行展开 K 线，点击名称查看详情
      </p>
    </div>

    <StockDetailDialog
      :stock="selected"
      kind="research"
      :initial-tab="detailInitialTab"
      :options-view="mode"
      :options-date="selectedDate || undefined"
      @update:open="selected = null"
    />
  </div>
</template>
