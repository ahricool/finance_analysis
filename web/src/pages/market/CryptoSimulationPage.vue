<script setup lang="ts">
import { computed } from 'vue';
import { usdt, type SimulationAccount } from '@/api/cryptoStrategy';
import { useCryptoSimulation } from '@/composables/useCryptoSimulation';
import { researchMetrics } from '@/utils/strategyResearch';
import DeclaredSymbols from '@/components/crypto-strategy/DeclaredSymbols.vue';
import ResearchWindows from '@/components/crypto-strategy/ResearchWindows.vue';
import StrategyPerformanceRow from '@/components/crypto-strategy/StrategyPerformanceRow.vue';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { ArrowUpRight } from 'lucide-vue-next';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import SimulationDetail from '@/components/crypto-strategy/SimulationDetail.vue';
import { Dialog, DialogContent, DialogTrigger } from '@/components/ui/dialog';
import { performanceTone as tone, signedValue, percentage, simulationMetrics } from '@/utils/cryptoSimulation';

const { snapshot, error, refresh } = useCryptoSimulation();
const status: Record<string, string> = {
  WAITING: '等待首次调度',
  WAITING_QUOTE: '等待新报价',
  STALE: '调度延迟',
  WAITING_BARS: '等待完整 K 线',
  WAITING_RTH_HISTORY: '等待美股正盘历史',
  ARMED: '开盘脉冲已确认',
  READY: '等待突破后报价',
  DISQUALIFIED: '当日脉冲未达标',
  INVALIDATED: '当日旗形已失效',
  EXPIRED: '当日开仓窗口已结束',
  ENTERED: '已入场',
  DONE: '当日交易已完成',
  EOD_CLOSE: '尾盘清仓待报价',
  RUNNING: '运行中',
  MAX_LOSS: '已达亏损上限',
};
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
        :metrics="[...metrics, ...researchMetrics(item.research)]"
        :data-testid="`sim-card-${item.strategy}`"
      >
        <template #identity>
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="text-lg font-semibold tracking-tight">
              {{ item.name }}
            </h2>
            <span class="rounded border bg-muted/40 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">{{ item.strategy }}</span>
            <Badge variant="secondary">
              {{ status[item.status] ?? item.status }}
            </Badge>
          </div>
          <p class="text-xs text-muted-foreground">
            {{ item.symbol }} · {{ holdingLabel(item) }}
          </p>
          <DeclaredSymbols :symbols="item.declared_symbols" />
        </template>
        <ResearchWindows
          class="px-4 pb-3"
          :windows="item.research?.windows_3_5_10d"
        />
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
          <DialogContent class="flex h-[min(90dvh,50rem)] max-h-[calc(100dvh-2rem)] min-w-0 flex-col gap-0 overflow-hidden p-0 sm:p-0 sm:max-w-5xl">
            <SimulationDetail
              :item="item"
              :metrics="metrics"
              :status="status[item.status] ?? item.status"
            />
          </DialogContent>
        </Dialog>
      </StrategyPerformanceRow>
    </div>
    <p
      v-if="snapshot"
      class="text-xs leading-relaxed text-muted-foreground"
    >
      累计盈亏含持仓浮盈亏。年化按实际运行时长以 365 天复利折算，运行时间较短时波动较大。
    </p>
  </main>
</template>
