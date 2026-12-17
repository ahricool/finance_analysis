<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { loadStrategyPeriods, type Environment, type StrategyPeriod } from '@/api/cryptoStrategy';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import AppPagination from '@/components/app/AppPagination.vue';
import { Table } from '@/components/ui/table';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import { sortField, sortTime, useTableSort } from '@/composables/useTableSort';
import { percentage, performanceTone, signedValue } from '@/utils/cryptoSimulation';
import { formatFullDateTimeWithTimezone } from '@/utils/format';

const props = defineProps<{
  environment: Environment;
  enabled?: boolean;
  liquidating?: boolean;
}>();
const periods = ref<StrategyPeriod[]>([]);
const error = ref<ParsedApiError | null>(null);
const loading = ref(true);
const failed = ref(false);
let controller: AbortController | undefined;
let timer: ReturnType<typeof setTimeout>;

async function refresh() {
  clearTimeout(timer);
  controller?.abort();
  controller = new AbortController();
  const { signal } = controller;
  loading.value = true;
  try {
    const result = await loadStrategyPeriods(props.environment, signal);
    if (signal.aborted) return;
    failed.value = false;
    periods.value = result;
    error.value = null;
  } catch (err) {
    if (signal.aborted) return;
    failed.value = true;
    periods.value = [];
    error.value = getParsedApiError(err);
  } finally {
    if (!signal.aborted) {
      loading.value = false;
      timer = setTimeout(refresh, 60_000);
    }
  }
}
defineExpose({ refresh });
watch(() => props.environment, () => {
  periods.value = [];
  error.value = null;
  void refresh();
}, { immediate: true });
onBeforeUnmount(() => { clearTimeout(timer); controller?.abort(); });

const current = computed(() => periods.value.find(row => row.ended_at == null));
const status = computed(() => props.liquidating ? '清仓核对中' :
  props.enabled == null ? '当前 · 开关未知' : props.enabled ? '运行中' : '当前 · 禁止增仓');
const columns: { key: keyof StrategyPeriod; label: string; text?: boolean }[] = [
  { key: 'name', label: '策略', text: true },
  { key: 'profit', label: '收益 (USDT)' },
  { key: 'return_rate', label: '收益率' },
  { key: 'annualized_return', label: '年化收益率' },
  { key: 'max_drawdown', label: '最大回撤' },
  { key: 'holding_seconds', label: '持仓时间' },
  { key: 'trade_count', label: '成交笔数' },
  { key: 'trades_per_day', label: '日均成交笔数' },
  { key: 'duration_seconds', label: '执行时长' },
  { key: 'start_equity', label: '期初权益' },
  { key: 'equity', label: '期末 / 当前权益' },
  { key: 'started_at', label: '开始时间', text: true },
  { key: 'ended_at', label: '结束时间', text: true },
];
const sort = useTableSort(() => periods.value.filter(row => row.ended_at != null), (row, key) => {
  if (key === 'started_at' || key === 'ended_at') return sortTime(row[key]);
  return sortField(row, key);
});
sort.sortKey = 'started_at';
sort.direction = 'desc';
const page = ref(1);
const pages = computed(() => Math.max(1, Math.ceil(sort.sorted.length / 10)));
const visible = computed(() => {
  const history = sort.sorted.slice((page.value - 1) * 10, page.value * 10);
  return current.value ? [current.value, ...history] : history;
});
watch([() => sort.sortKey, () => sort.direction, () => current.value?.id], () => { page.value = 1; });
watch(pages, value => { page.value = Math.min(value, page.value); });

function duration(seconds: number | null) {
  if (seconds == null) return '—';
  if (seconds > 0 && seconds < 1) return '<1秒';
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  if (hours >= 24) return `${Math.floor(hours / 24)}天 ${hours % 24}时 ${minutes % 60}分`;
  if (hours) return `${hours}时 ${minutes % 60}分`;
  return (minutes ? minutes + '分 ' : '') + Math.floor(seconds % 60) + '秒';
}
</script>

<template>
  <section
    class="min-w-0 space-y-3 rounded-xl border bg-card p-4 sm:p-5"
    data-testid="strategy-periods"
  >
    <header class="flex flex-wrap items-baseline justify-between gap-2">
      <h2 class="text-lg font-semibold">
        策略执行记录
      </h2>
      <span
        v-if="current"
        class="text-xs text-muted-foreground"
      >{{ current.as_of ? '数据截至 ' + formatFullDateTimeWithTimezone(current.as_of) : '等待本期账户同步' }}</span>
    </header>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="refresh"
      @dismiss="error = null"
    />
    <p
      v-else-if="!periods.length"
      class="py-5 text-center text-sm text-muted-foreground"
      role="status"
    >
      {{ loading ? '正在加载执行记录…' : failed ? '执行记录暂不可用' : '暂无策略执行记录' }}
    </p>
    <template v-else>
      <Table
        container-class="rounded-md border"
        class="whitespace-nowrap text-right tabular-nums max-sm:[&_th]:px-2 max-sm:[&_td]:px-2"
        aria-label="策略执行记录"
      >
        <thead class="bg-muted/50">
          <tr>
            <SortableTableHeader
              v-for="column in columns"
              :key="column.key"
              v-bind="sort.header(column.key)"
              :label="column.label"
              :align="column.text ? 'left' : 'right'"
              :class="{ 'sticky left-0 z-10 bg-muted': column.key === 'name' }"
            />
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="row in visible"
            :key="row.id"
            class="border-t [&>td]:py-3 sm:[&>td]:px-4"
            :class="{ 'bg-brand/5': !row.ended_at }"
          >
            <td class="sticky left-0 min-w-32 bg-card text-left sm:min-w-56">
              <div class="flex max-w-28 flex-wrap items-center gap-1 whitespace-normal font-medium sm:max-w-56">
                {{ row.name }}
                <span
                  v-if="!row.ended_at"
                  class="rounded bg-brand/10 px-1.5 py-0.5 text-xs text-brand"
                >{{ status }}</span>
              </div>
              <div class="mt-1 max-w-28 whitespace-normal break-all text-xs text-muted-foreground sm:max-w-56">
                {{ row.strategy }}
              </div>
            </td>
            <td :class="performanceTone(row.profit)">
              {{ signedValue(row.profit) }}
            </td>
            <td :class="performanceTone(row.return_rate)">
              {{ percentage(row.return_rate) }}
            </td>
            <td :class="performanceTone(row.annualized_return)">
              {{ percentage(row.annualized_return) }}
            </td>
            <td>{{ row.max_drawdown == null ? '—' : (row.max_drawdown * 100).toFixed(2) + '%' }}</td>
            <td>{{ duration(row.holding_seconds) }}</td>
            <td>{{ row.trade_count ?? '—' }}</td>
            <td>{{ row.trades_per_day?.toFixed(2) ?? '—' }}</td>
            <td>{{ duration(row.duration_seconds) }}</td>
            <td>{{ row.start_equity.toFixed(2) }}</td>
            <td>{{ row.equity?.toFixed(2) ?? '—' }}</td>
            <td class="text-left">
              {{ formatFullDateTimeWithTimezone(row.started_at) }}
            </td>
            <td class="text-left">
              {{ row.ended_at ? formatFullDateTimeWithTimezone(row.ended_at) : '未结束' }}
            </td>
          </tr>
        </tbody>
      </Table>
      <AppPagination
        :current-page="page"
        :total-pages="pages"
        @page-change="page = $event"
      />
      <p class="text-xs leading-relaxed text-muted-foreground">
        收益只计策略持仓的已实现和浮动盈亏、手续费及资金费。各仓收益除以该仓首次开仓时的账户总权益后相加，出入金不计收益。最大回撤按策略净值计算。
        年化按 365 天复利折算，短期波动可能很大。日均笔数按已同步成交折算至 24 小时。多合约同时持仓只计一次，缺失值显示「—」。
      </p>
    </template>
  </section>
</template>
