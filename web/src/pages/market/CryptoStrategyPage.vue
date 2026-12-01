<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue';
import { loadBacktests, type HistoricalStrategy } from '@/api/cryptoStrategy';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import StrategyPerformanceRow from '@/components/crypto-strategy/StrategyPerformanceRow.vue';
import { signedValue, performanceTone } from '@/utils/cryptoSimulation';

const presets = ref<HistoricalStrategy[]>([]);
const error = ref<ParsedApiError | null>(null);
const loading = ref(true);
const controller = new AbortController();
const rows = computed(() => presets.value.map(item => {
  const research = item.research;
  const metrics = research || item.backtest != null ? [
    { label: '年化收益率', value: research ? signedValue(research.cagr_pct) + '%' : '—', color: performanceTone(research?.cagr_pct ?? null) },
    { label: '最大回撤', value: research ? research.max_dd_pct.toFixed(2) + '%' : '—' },
    { label: '回测净收益', hint: '按 1,000 USDT 初始权益回测', value: signedValue(item.backtest), unit: item.backtest == null ? '' : 'USDT' },
    { label: '夏普比率', value: research?.sharpe.toFixed(2) ?? '—' },
    { label: 'Calmar 比率', value: research?.calmar.toFixed(2) ?? '—' },
  ] : [];
  return { item, metrics };
}));
async function load() {
  loading.value = true;
  try { presets.value = (await loadBacktests(controller.signal)).items; error.value = null; }
  catch (err) { if (!controller.signal.aborted) error.value = getParsedApiError(err); }
  finally { loading.value = false; }
}
onMounted(load);
onBeforeUnmount(() => controller.abort());
</script>

<template>
  <main class="space-y-5 py-6">
    <header class="flex flex-wrap items-end justify-between gap-3 border-b pb-5">
      <div>
        <h1 class="text-3xl font-semibold tracking-tight">
          Strategy
        </h1>
        <p class="mt-2 text-sm text-muted-foreground">
          合约策略 · 历史回测表现
        </p>
      </div>
      <p
        v-if="presets.length"
        class="text-xs text-muted-foreground"
      >
        {{ presets.length }} 套策略
      </p>
    </header>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="load"
    />
    <p v-if="loading">
      正在读取历史回测…
    </p>
    <div class="flex min-w-0 flex-col gap-3">
      <StrategyPerformanceRow
        v-for="{ item, metrics } in rows"
        :key="item.key"
        :metrics="metrics"
        :data-testid="`strategy-card-${item.key}`"
      >
        <template #identity>
          <h2 class="text-lg font-semibold tracking-tight">
            {{ item.name }}
          </h2>
          <p
            v-if="item.research"
            class="text-xs text-muted-foreground"
          >
            {{ item.research.scope }} · {{ item.research.eval_minutes }}m 窗口
          </p>
        </template>
        <template #empty>
          <p class="text-sm text-muted-foreground">
            暂无回测数据
          </p>
        </template>
        <p class="border-t px-4 py-2.5 text-xs leading-relaxed text-muted-foreground sm:px-5">
          {{ item.description }}
        </p>
      </StrategyPerformanceRow>
    </div>
  </main>
</template>
