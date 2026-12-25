<script setup lang="ts">
import { directionSurfaceClass, signedTextClass } from '@/utils/marketTone';
import { formatFullDateTimeWithTimezone } from '@/utils/format';
import ContractLink from '@/components/contracts/ContractLink.vue';
import ContractRowChart from '@/components/contracts/ContractRowChart.vue';
import InstrumentTable from '@/components/market-data/instrument-table/InstrumentTable.vue';
import InstrumentRow from '@/components/market-data/instrument-table/InstrumentRow.vue';
import { computed, ref, watch } from 'vue';
import type { Row } from '@/api/paperTrade';
import { useTableSort, sortField, sortNumber } from '@/composables/useTableSort';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import AppPagination from '@/components/app/AppPagination.vue';

import type { ContractQuote } from '@/api/contracts';

export interface Column { key: string; label: string; numeric?: boolean; time?: boolean; suffix?: string; pnl?: boolean }
const props = defineProps<{ rows: Row[]; columns: Column[]; contracts?: Map<string, ContractQuote> }>();
const contractTable = computed(() => props.columns.some(col => col.key === 'symbol'));
function contractSymbol(row: Row) { return contractTable.value && typeof row.symbol === 'string' ? row.symbol : ''; }
function recordKey(row: Row) {
  if (typeof row.key === 'string') return row.key;
  return JSON.stringify([row.symbol, row.id, row.algoId, row.orderId, row.positionSide, row.time, row.tranId, row.incomeType, row.asset]);
}
function contract(row: Row): ContractQuote {
  const symbol = contractSymbol(row);
  return props.contracts?.get(symbol) ?? { symbol, underlying_symbol: null, category: '', quote: null };
}
const sort = useTableSort(() => props.rows, (row, key) => {
  const value = sortField(row, key);
  const column = props.columns.find(c => c.key === key);
  return column?.time ? (typeof value === 'number' ? value : Date.parse(String(value))) :
    column?.numeric ? sortNumber(value) : value;
});
const page = ref(1);
const pages = computed(() => Math.max(1, Math.ceil(props.rows.length / 10)));
const visible = computed(() => sort.sorted.slice((page.value - 1) * 10, page.value * 10));
watch(() => sort.sortKey + sort.direction, () => { page.value = 1; });
watch(pages, value => { page.value = Math.min(page.value, value); });
const labels: Record<string, string> = {
  MANUAL_CLOSE: '一键平仓', STRATEGY: 'FA 策略', MIXED: '策略与外部混合', EXTERNAL: 'App / 外部',
  UNKNOWN: '待核对', PARTIALLY_FILLED: '部分成交', FILLED: '已成交', CANCELED: '已取消',
  NEW: '挂单', TRIGGERED: '已触发', EXPIRED: '已失效', REJECTED: '已拒绝',
  LONG: '多头', SHORT: '空头', BOTH: '净持仓', BUY: '买入', SELL: '卖出',
  CROSSED: '全仓', ISOLATED: '逐仓',
  MARKET: '市价', LIMIT: '限价', STOP: '止损限价', STOP_MARKET: '止损市价',
  TAKE_PROFIT: '止盈限价', TAKE_PROFIT_MARKET: '止盈市价', TRAILING_STOP_MARKET: '跟踪止损',
  cross: '全仓', isolated: '逐仓', REALIZED_PNL: '已实现盈亏', COMMISSION: '手续费', FUNDING_FEE: '资金费',
};
const directions: Record<string, string> = { LONG: 'bullish', BUY: 'bullish', SHORT: 'bearish', SELL: 'bearish' };
const profitFormat = new Intl.NumberFormat('en-US', {
  minimumFractionDigits: 2, maximumFractionDigits: 8, signDisplay: 'exceptZero',
});
function display(row: Row, column: Column) {
  const value = sortField(row, column.key);
  if (value == null || value === '') return '—';
  if (column.pnl) {
    const profit = sortNumber(value);
    return profit == null ? '—' : profitFormat.format(profit);
  }
  if (column.key === 'fundingRate') {
    const rate = sortNumber(value);
    return rate == null ? '—' : (rate * 100).toLocaleString('en-US', { maximumFractionDigits: 6 }) + '%';
  }
  if (column.key === 'liquidationPrice' && sortNumber(value) === 0) return '—';
  if (column.suffix) return String(value) + column.suffix;
  if (column.time) {
    return formatFullDateTimeWithTimezone(typeof value === 'number' ? value : String(value));
  }
  if (column.numeric && !['exposure', 'weight'].includes(column.key) && typeof value === 'string' && /^-?\d+\.\d+$/.test(value)) {
    return value.replace(/0+$/, '').replace(/\.$/, '');
  }
  if (typeof value === 'boolean') return value ? '已启用' : '已暂停';
  if (typeof value === 'string' && labels[value]) return labels[value];
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}
</script>

<template>
  <div class="min-w-0 space-y-3">
    <div class="overflow-x-auto rounded-md border">
      <InstrumentTable
        :charts="contractTable && rows.length > 0"
        class="w-full text-sm max-sm:text-xs max-sm:[&_th]:px-1.5 max-sm:[&_td]:px-1.5
          max-sm:[&_.instrument-column_button]:max-w-20 max-sm:[&_.instrument-column_button_strong]:block"
      >
        <thead class="bg-muted/50">
          <tr>
            <SortableTableHeader
              v-for="column in columns"
              :key="column.key"
              :label="column.label"
              v-bind="sort.header(column.key)"
              :align="column.numeric ? 'right' : 'left'"
              :class="{ 'instrument-column': column.key === 'symbol' }"
            />
          </tr>
        </thead>
        <tbody>
          <InstrumentRow
            v-for="(row, index) in visible"
            :key="contractSymbol(row) ? recordKey(row) : index"
            :symbol="contractSymbol(row)"
            :row-id="recordKey(row)"
            class="border-t"
          >
            <td
              v-for="column in columns"
              :key="column.key"
              class="whitespace-nowrap px-3 py-2 tabular-nums"
              :class="{ 'instrument-column': column.key === 'symbol', 'text-right': column.numeric }"
            >
              <ContractLink
                v-if="column.key === 'symbol' && contractSymbol(row)"
                :symbol="contractSymbol(row)"
                :contract="contract(row)"
              />
              <span
                v-else-if="(column.key === 'side' || column.key === 'direction') && directions[String(row[column.key])]"
                class="inline-flex rounded-md border px-1.5 py-0.5 text-xs font-semibold"
                :class="directionSurfaceClass(directions[String(row[column.key])]!)"
              >{{ display(row, column) }}</span>
              <span
                v-else-if="column.pnl"
                class="font-semibold"
                :class="signedTextClass(sortNumber(row[column.key]))"
              >{{ display(row, column) }}</span>
              <slot
                v-else
                :name="column.key"
                :row="row"
              >
                {{ display(row, column) }}
              </slot>
            </td>
            <template #chart="{ period }">
              <ContractRowChart
                :row="contract(row)"
                :period="period"
              />
            </template>
          </InstrumentRow>
          <tr v-if="!rows.length">
            <td
              :colspan="columns.length"
              class="py-8 text-center text-muted-foreground"
            >
              暂无记录
            </td>
          </tr>
        </tbody>
      </InstrumentTable>
    </div>
    <AppPagination
      :current-page="page"
      :total-pages="pages"
      @page-change="page = $event"
    />
  </div>
</template>
