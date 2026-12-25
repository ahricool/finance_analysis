<script setup lang="ts">
import { computed } from 'vue';
import { usdt, type SimulationAccount, type OpenSimulationPosition, type SimulationTrade } from '@/api/cryptoStrategy';
import type { Metric } from '@/components/strategies/StrategyPerformanceRow.vue';
import SimulationDetailLayout from '@/components/strategies/SimulationDetailLayout.vue';
import { Badge } from '@/components/ui/badge';
import ContractResearchPanel from './ContractResearchPanel.vue';
import SimulationTable from '@/components/intraday-options/SimulationTable.vue';
import { formatDateTime } from '@/utils/format';
import { performanceTone, signedValue } from '@/utils/cryptoSimulation';
import { sortField } from '@/composables/useTableSort';

const props = defineProps<{ item: SimulationAccount; metrics: Metric[]; status: string }>();
const reasons: Record<string, string> = {
  CHANNEL_STOP: '海龟保护止损', INITIAL_STOP: 'ATR 初始止损', RATCHET_LOCK: '1档棘轮锁盈',
  STALL_EXIT: '持仓停滞退出', RATCHET_TRAIL: '2档峰值追踪', TREND_EXIT: '趋势转弱退出', STOP_LOSS: '止损',
  MAX_LOSS: '亏损上限', OPPOSITE_SIGNAL: '反向信号', REBALANCE_TRIM: '调仓减仓', UNIVERSE_EXIT: '合约池移出',
};
const stages: Record<number, string> = { 0: '初始保护', 1: '1档锁盈', 2: '2档追踪' };
const positionStage = (stage: number, units?: number | null) => units ? `金字塔 ${units}/3 单元` : stages[stage] ?? `阶段${stage}`;
const stamp = (v: number | null) => v == null ? '—' : formatDateTime(new Date(v).toISOString());
const positionRows = computed(() => props.item.open_positions ?? []);
const tradeRows = computed(() => props.item.trades.map((row, index) => ({ ...row, index })));
const positionColumns = [
  { key: 'symbol', label: '合约' }, { key: 'quantity', label: '方向 / 数量', numeric: true },
  { key: 'entry', label: '开仓价', numeric: true }, { key: 'mark', label: '现价', numeric: true },
  { key: 'unrealized', label: '浮动盈亏', numeric: true }, { key: 'stage', label: '保护阶段' },
];
const tradeColumns = [
  { key: 'symbol', label: '合约' }, { key: 'quantity', label: '方向 / 数量', numeric: true },
  { key: 'entry', label: '开仓价', numeric: true }, { key: 'opened', label: '开仓时间' },
  { key: 'exit', label: '平仓价', numeric: true }, { key: 'closed', label: '平仓时间' },
  { key: 'profit', label: '盈亏', numeric: true }, { key: 'reason', label: '状态 / 原因' },
];
function positionValue(row: OpenSimulationPosition, key: string): unknown {
  return key === 'quantity' ? Math.abs(row.quantity) : sortField(row, key);
}
function tradeValue(row: SimulationTrade, key: string): unknown {
  return key === 'quantity' ? Math.abs(row.quantity) : key === 'symbol' ? row.symbol ?? props.item.symbol : sortField(row, key);
}
const pnlMetrics = computed(() => [
  { label: '已实现盈亏', value: signedValue(props.item.realized), color: performanceTone(props.item.realized), unit: 'USDT' },
  { label: '浮动盈亏', value: signedValue(props.item.unrealized), color: performanceTone(props.item.unrealized), unit: 'USDT' },
]);
</script>
<template>
  <SimulationDetailLayout
    :strategy-key="item.strategy"
    :name="item.name"
    :status="status"
    :description="`合约策略模拟 · ${item.symbol}`"
    :metadata="item.metadata"
    :fallback-description="item.description"
    :rules="item.rules"
    :metrics="metrics"
  >
    <template #overview>
      <div class="grid grid-cols-2 gap-3">
        <div
          v-for="metric in pnlMetrics"
          :key="metric.label"
          class="rounded-xl border bg-card p-4"
        >
          <p class="text-xs text-muted-foreground">
            {{ metric.label }}
          </p>
          <p
            :class="metric.color"
            class="mt-2 text-xl font-semibold tabular-nums"
          >
            {{ metric.value }} <span class="text-xs font-normal text-muted-foreground">USDT</span>
          </p>
        </div>
      </div>
      <section class="rounded-xl border p-4">
        <h3 class="font-semibold">
          运行状态
        </h3>
        <dl class="mt-3 grid gap-4 sm:grid-cols-2">
          <div>
            <dt class="text-xs text-muted-foreground">
              启动时间
            </dt><dd class="mt-1 font-medium">
              {{ stamp(item.started) }}
            </dd>
          </div>
          <div>
            <dt class="text-xs text-muted-foreground">
              最近评估
            </dt><dd class="mt-1 font-medium">
              {{ stamp(item.evaluated) }}
            </dd>
          </div>
          <div>
            <dt class="text-xs text-muted-foreground">
              参考报价
            </dt><dd class="mt-1 font-medium tabular-nums">
              {{ usdt(item.price) }}
            </dd>
          </div>
          <div>
            <dt class="text-xs text-muted-foreground">
              报价时间
            </dt><dd class="mt-1 font-medium">
              {{ stamp(item.quote_time) }}
            </dd>
          </div>
        </dl>
      </section>
      <p class="text-xs text-muted-foreground">
        累计盈亏含持仓浮动盈亏；短期年化可能波动较大。模拟手续费、滑点和资金费均为零。
      </p>
    </template>
    <template #positions>
      <div class="flex items-center justify-between gap-2">
        <h3 class="font-semibold">
          当前持仓
        </h3><Badge variant="outline">
          {{ positionRows.length }} 笔
        </Badge>
      </div>
      <div class="overflow-hidden rounded-xl border">
        <SimulationTable
          :rows="positionRows"
          :columns="positionColumns"
          :value="positionValue"
          :row-key="row => row.symbol"
          label="当前合约持仓"
          :empty="item.open_positions == null ? '当前持仓明细暂缺，请查看最近交易中的未平仓记录' : '当前持仓：空仓'"
        >
          <template #cell="{ row, column }">
            <strong v-if="column === 'symbol'">{{ row.symbol }}</strong>
            <template v-else-if="column === 'quantity'">
              <span :class="performanceTone(row.quantity)">{{ row.quantity > 0 ? '做多' : '做空' }}</span> {{ Math.abs(row.quantity).toPrecision(5) }}
            </template>
            <span
              v-else-if="column === 'unrealized'"
              :class="performanceTone(row.unrealized)"
            >{{ usdt(row.unrealized) }}</span>
            <template v-else-if="column === 'stage'">
              <Badge variant="outline">
                {{ positionStage(row.stage, row.units) }}
              </Badge>
              <p
                v-if="row.stop_price"
                class="mt-1 text-xs text-muted-foreground"
              >
                保护价 {{ usdt(Number(row.stop_price)) }}
              </p>
            </template>
            <span v-else>{{ usdt(column === 'entry' ? row.entry : row.mark) }}</span>
          </template>
        </SimulationTable>
      </div>
    </template>
    <template #trades>
      <div class="flex items-center justify-between gap-2">
        <h3 class="font-semibold">
          最近模拟交易
        </h3><Badge variant="outline">
          {{ tradeRows.length }} 笔
        </Badge>
      </div>
      <div class="overflow-hidden rounded-xl border">
        <SimulationTable
          :rows="tradeRows"
          :columns="tradeColumns"
          :value="tradeValue"
          :row-key="row => row.index"
          default-time-key="opened"
          label="合约模拟成交"
          empty="暂无模拟成交"
        >
          <template #cell="{ row, column }">
            <strong v-if="column === 'symbol'">{{ row.symbol ?? item.symbol }}</strong>
            <template v-else-if="column === 'quantity'">
              <span :class="performanceTone(row.quantity)">{{ row.quantity > 0 ? '做多' : '做空' }}</span> {{ Math.abs(row.quantity).toPrecision(5) }}
            </template>
            <span
              v-else-if="column === 'profit'"
              :class="performanceTone(row.profit)"
            >{{ usdt(row.profit) }}</span>
            <span
              v-else-if="column === 'opened' || column === 'closed'"
              class="whitespace-nowrap text-xs"
            >{{ stamp(column === 'opened' ? row.opened : row.closed) }}</span>
            <span
              v-else-if="column === 'reason'"
              class="whitespace-nowrap"
            >{{ row.closed ? reasons[row.reason ?? ''] ?? row.reason : '持仓中 · ' + positionStage(row.stage ?? 0, row.units) }}</span>
            <span v-else>{{ usdt(column === 'entry' ? row.entry : row.exit) }}</span>
          </template>
        </SimulationTable>
      </div>
    </template>
    <template #research>
      <ContractResearchPanel :research="item.research" />
    </template>
  </SimulationDetailLayout>
</template>
