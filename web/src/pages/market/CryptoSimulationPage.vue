<script setup lang="ts">
import { computed } from 'vue';
import { usdt, type SimulationAccount } from '@/api/cryptoStrategy';
import { useCryptoSimulation } from '@/composables/useCryptoSimulation';
import StrategyPerformanceRow from '@/components/crypto-strategy/StrategyPerformanceRow.vue';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { ArrowUpRight } from 'lucide-vue-next';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import TradeAlertSwitch from '@/components/market-data/TradeAlertSwitch.vue';
import { performanceTone as tone, signedValue, percentage, simulationMetrics } from '@/utils/cryptoSimulation';
import { formatDateTime } from '@/utils/format';

const { snapshot, error, refresh } = useCryptoSimulation();
const status: Record<string, string> = {
  WAITING: '等待首次调度',
  WAITING_QUOTE: '等待新报价',
  STALE: '调度延迟',
  WAITING_BARS: '等待完整 K 线',
  RUNNING: '运行中',
  MAX_LOSS: '已达亏损上限',
};
const reasons: Record<string, string> = {
  CHANNEL_STOP: '海龟保护止损',
  INITIAL_STOP: 'ATR 初始止损',
  RATCHET_LOCK: '1档棘轮锁盈',
  RATCHET_TRAIL: '2档峰值追踪',
  TREND_EXIT: '趋势转弱退出',
  STOP_LOSS: '止损',
  MAX_LOSS: '亏损上限',
  OPPOSITE_SIGNAL: '反向信号',
  REBALANCE_TRIM: '调仓减仓',
};
const stageLabels: Record<number, string> = {
  0: '初始保护',
  1: '1档锁盈',
  2: '2档追踪',
};
const positionStage = (stage: number, units?: number | null) => units ? `金字塔 ${units}/3 单元` : stageLabels[stage] ?? `阶段${stage}`;
const stamp = (v: number | null) => v == null ? '—' : formatDateTime(new Date(v).toISOString());

function holdingLabel(item: SimulationAccount): string {
  const openList = item.open_positions ?? item.trades.filter(t => t.closed === null);
  return openList.length ? `持仓 ${openList.length} 笔` : '空仓';
}

const amount = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const accounts = computed(() => (snapshot.value?.items ?? []).map(item => {
  const { days, change, annual, pnl } = simulationMetrics(item, snapshot.value!.initial_equity);
  const elapsed = days == null ? '—' : days > 0 && days < 0.01 ? '<0.01' : Number(days.toFixed(2)).toString();
  return { item, metrics: [
    { label: '累计收益率', value: percentage(change), color: tone(change) },
    { label: '累计年化收益率', value: percentage(annual), color: tone(annual), hint: '从启动到最近评估，按 365 天复利折算' },
    { label: '累计盈亏', value: signedValue(pnl), color: tone(pnl) },
    { label: '账户权益', value: item.equity == null ? '—' : amount.format(item.equity) },
    { label: '运行时间', value: elapsed, unit: days == null ? '' : '天' },
  ] };
}));
</script>

<template>
  <main class="page-shell min-w-0 space-y-5">
    <header class="flex flex-wrap items-end justify-between gap-3 border-b pb-5">
      <div>
        <h1 class="text-3xl font-semibold tracking-tight">
          合约策略模拟
        </h1>
        <p
          v-if="snapshot"
          class="mt-2 text-sm text-muted-foreground"
        >
          {{ snapshot.items.length }} 个独立模拟账户 · 每个策略初始权益 {{ usdt(snapshot.initial_equity) }}
        </p>
      </div>
      <p class="text-xs text-muted-foreground">
        每 5 秒更新 · 金额单位 USDT
      </p>
    </header>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="refresh"
    />
    <p v-if="!snapshot && !error">
      正在读取模拟账户…
    </p>
    <div class="flex min-w-0 flex-col gap-3">
      <StrategyPerformanceRow
        v-for="{ item, metrics } in accounts"
        :key="item.strategy"
        :metrics="metrics"
        :data-testid="`sim-card-${item.strategy}`"
      >
        <template #identity>
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="text-lg font-semibold tracking-tight">
              {{ item.name }}
            </h2>
            <Badge variant="secondary">
              {{ status[item.status] ?? item.status }}
            </Badge>
          </div>
          <p class="text-xs text-muted-foreground">
            {{ item.symbol }} · {{ holdingLabel(item) }}
          </p>
        </template>
        <Dialog>
          <DialogTrigger as-child>
            <Button
              variant="ghost"
              size="sm"
              class="mb-3 ml-4"
            >
              查看持仓、成交与规则 <ArrowUpRight class="size-4" />
            </Button>
          </DialogTrigger>
          <DialogContent class="max-h-[90dvh] overflow-y-auto sm:max-w-5xl">
            <DialogTitle>{{ item.name }}</DialogTitle>
            <DialogDescription>合约策略模拟 · {{ item.symbol }}</DialogDescription>
            <p v-if="item.description">
              {{ item.description }}
            </p>
            <TradeAlertSwitch :venue="{ strategy: item.strategy }" />
            <p>账户权益 {{ usdt(item.equity) }} · 累计收益 {{ signedValue(simulationMetrics(item, snapshot!.initial_equity).pnl) }} USDT · 已实现 {{ signedValue(item.realized) }} · 浮动盈亏 {{ signedValue(item.unrealized) }}</p>
            <div
              v-if="item.open_positions?.length"
              class="space-y-1 rounded-md bg-muted/40 p-3 text-xs"
            >
              <p class="font-medium text-foreground">
                当前持仓 ({{ item.open_positions.length }})
              </p>
              <p
                v-for="pos in item.open_positions"
                :key="pos.symbol"
                class="flex flex-wrap justify-between gap-2 text-muted-foreground"
              >
                <span>
                  {{ pos.symbol }} · {{ pos.quantity > 0 ? '做多' : '做空' }} {{ Math.abs(pos.quantity).toPrecision(5) }}
                  ({{ positionStage(pos.stage, pos.units) }})
                </span>
                <span>开仓 {{ usdt(pos.entry) }} → 现价 {{ usdt(pos.mark) }} · 浮盈 {{ usdt(pos.unrealized) }}<template v-if="pos.units && pos.stop_price"> · 保护价 {{ usdt(Number(pos.stop_price)) }}</template></span>
              </p>
            </div>

            <p v-else>
              当前持仓：空仓
            </p>
            <div class="text-sm text-muted-foreground">
              <p>参考报价 {{ usdt(item.price) }} · {{ stamp(item.quote_time) }}</p>
              <p>启动 {{ stamp(item.started) }} · 最近评估 {{ stamp(item.evaluated) }}</p>
            </div>
            <p
              v-if="item.research"
              class="text-xs text-muted-foreground"
            >
              历史研究回测 · 年化 {{ percentage(item.research.cagr_pct / 100) }} · 最大回撤 {{ item.research.max_dd_pct.toFixed(2) }}% · {{ item.research.eval_minutes }}m 窗口
            </p>
            <h3 class="font-medium">
              最近交易
            </h3>
            <p
              v-if="!item.trades.length"
              class="mt-2 text-sm"
            >
              暂无模拟成交
            </p>
            <ol class="divide-y">
              <li
                v-for="(trade, idx) in item.trades"
                :key="`${trade.symbol ?? item.symbol}-${trade.opened}-${idx}`"
                class="space-y-1 py-2 text-sm"
              >
                <p>
                  <span
                    v-if="trade.symbol"
                    class="font-medium"
                  >{{ trade.symbol }} · </span>{{ trade.quantity > 0 ? '做多' : '做空' }}
                  {{ Math.abs(trade.quantity).toPrecision(5) }} · 开仓 {{ usdt(trade.entry) }} · {{ stamp(trade.opened) }}
                </p>
                <p v-if="trade.closed">
                  {{ reasons[trade.reason ?? ''] ?? trade.reason }} · 平仓 {{ usdt(trade.exit) }} · {{ stamp(trade.closed) }} · 盈亏 {{ usdt(trade.profit) }}
                </p>
                <p v-else>
                  持仓中 ({{ positionStage(trade.stage ?? 0, trade.units) }})
                </p>
              </li>
            </ol>
          </DialogContent>
        </Dialog>
      </StrategyPerformanceRow>
    </div>
    <p
      v-if="snapshot"
      class="text-xs leading-relaxed text-muted-foreground"
    >
      累计盈亏含持仓浮盈亏。年化按实际运行时长以 365 天复利折算，运行时间较短时波动较大。模拟手续费、滑点和资金费均为零。
    </p>
  </main>
</template>
