<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue';
import { loadSimulation, usdt } from '@/api/cryptoStrategy';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { formatDateTime } from '@/utils/format';

const snapshot = ref<Awaited<ReturnType<typeof loadSimulation>>>();
const error = ref<ParsedApiError | null>(null);
const controller = new AbortController();
let timer: ReturnType<typeof setTimeout>;
const status: Record<string, string> = {
  WAITING: '等待首次调度', WAITING_QUOTE: '等待新报价', STALE: '调度延迟',
  WAITING_BARS: '等待完整 K 线', RUNNING: '运行中', MAX_LOSS: '已达亏损上限',
};
const reasons: Record<string, string> = {
  DRIVE_STOP: '驱动策略保护退出', STOP_LOSS: '止损', MAX_LOSS: '亏损上限', OPPOSITE_SIGNAL: '反向信号',
};
const stamp = (v: number | null) => v == null ? '—' : formatDateTime(new Date(v).toISOString());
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
      每个策略初始权益 {{ usdt(snapshot.initial_equity) }}，每 5 秒按最新合约报价模拟成交。手续费、滑点和资金费均为零。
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
      >
        <header class="flex flex-wrap items-baseline justify-between gap-2">
          <h2 class="text-xl font-semibold">
            {{ item.name }}
          </h2>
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
        <div class="text-sm text-muted-foreground">
          <p>估值报价 {{ usdt(item.price) }} · {{ stamp(item.quote_time) }}</p>
          <p>启动 {{ stamp(item.started) }} · 最近评估 {{ stamp(item.evaluated) }}</p>
        </div>
        <details>
          <summary class="cursor-pointer font-medium">
            {{ item.trades[0]?.closed === null ? (item.trades[0].quantity > 0 ? '持有多仓' : '持有空仓') : '空仓' }} · 最近交易
          </summary>
          <p
            v-if="!item.trades.length"
            class="mt-2 text-sm"
          >
            暂无模拟成交
          </p>
          <ol class="divide-y">
            <li
              v-for="trade in item.trades"
              :key="trade.opened"
              class="space-y-1 py-2 text-sm"
            >
              <p>{{ trade.quantity > 0 ? '做多' : '做空' }} {{ Math.abs(trade.quantity).toPrecision(5) }} · 开仓 {{ usdt(trade.entry) }} · {{ stamp(trade.opened) }}</p>
              <p v-if="trade.closed">
                {{ reasons[trade.reason ?? ''] }} · 平仓 {{ usdt(trade.exit) }} · {{ stamp(trade.closed) }} · 盈亏 {{ usdt(trade.profit) }}
              </p>
              <p v-else>
                持仓中
              </p>
            </li>
          </ol>
        </details>
      </article>
    </div>
  </main>
</template>
