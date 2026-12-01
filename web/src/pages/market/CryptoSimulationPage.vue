<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue';
import { loadSimulation, usdt, type SimulationAccount } from '@/api/cryptoStrategy';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { formatDateTime } from '@/utils/format';

const snapshot = ref<Awaited<ReturnType<typeof loadSimulation>>>();
const error = ref<ParsedApiError | null>(null);
const controller = new AbortController();
let timer: ReturnType<typeof setTimeout>;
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

async function refresh() {
  clearTimeout(timer);
  try {
    snapshot.value = await loadSimulation(controller.signal);
    error.value = null;
  } catch (e) {
    if (!controller.signal.aborted) error.value = getParsedApiError(e);
  } finally {
    if (!controller.signal.aborted) timer = setTimeout(refresh, 5000);
  }
}
onMounted(refresh);
onUnmounted(() => { clearTimeout(timer); controller.abort(); });
</script>

<template>
  <main class="space-y-5 py-6">
    <h1 class="text-3xl font-semibold">
      合约策略模拟
    </h1>
    <p
      v-if="snapshot"
      class="text-sm text-muted-foreground"
    >
      每个策略初始权益 {{ usdt(snapshot.initial_equity) }}，每 5 秒按最新合约报价更新估值与持仓保护，按各策略闭合窗口独立决策。手续费、滑点和资金费均为零。
    </p>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="refresh"
    />
    <p v-if="!snapshot && !error">
      正在读取模拟账户…
    </p>
    <div class="grid items-start gap-4 xl:grid-cols-2">
      <article
        v-for="item in snapshot?.items"
        :key="item.strategy"
        class="space-y-4 rounded-lg border bg-card p-5"
        :data-testid="`sim-card-${item.strategy}`"
      >
        <header class="flex flex-wrap items-baseline justify-between gap-2">
          <div class="space-y-1">
            <h2 class="text-xl font-semibold">
              {{ item.name }}
            </h2>
            <p
              v-if="item.research"
              class="text-xs text-muted-foreground"
            >
              2026 研究回测年化 +{{ item.research.cagr_pct.toFixed(2) }}% · 最大回撤 {{ item.research.max_dd_pct.toFixed(2) }}% · {{ item.research.eval_minutes }}m 窗口
            </p>
          </div>
          <span class="text-sm">{{ item.symbol }} · {{ status[item.status] ?? item.status }}</span>
        </header>
        <dl class="grid grid-cols-2 gap-3 text-sm">
          <div>
            <dt>账户权益</dt><dd class="text-lg font-semibold">
              {{ usdt(item.equity) }}
            </dd>
          </div>
          <div><dt>累计收益率</dt><dd>{{ item.equity == null ? '—' : ((item.equity / snapshot!.initial_equity - 1) * 100).toFixed(2) + '%' }}</dd></div>
          <div><dt>已实现盈亏</dt><dd>{{ usdt(item.realized) }}</dd></div>
          <div><dt>浮动盈亏</dt><dd>{{ usdt(item.unrealized) }}</dd></div>
        </dl>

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

        <div class="text-sm text-muted-foreground">
          <p>参考报价 {{ usdt(item.price) }} · {{ stamp(item.quote_time) }}</p>
          <p>启动 {{ stamp(item.started) }} · 最近评估 {{ stamp(item.evaluated) }}</p>
        </div>
        <details>
          <summary class="cursor-pointer font-medium">
            {{ holdingLabel(item) }} · 最近交易
          </summary>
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
        </details>
      </article>
    </div>
  </main>
</template>
