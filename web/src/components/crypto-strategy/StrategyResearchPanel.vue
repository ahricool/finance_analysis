<script setup lang="ts">
import { computed } from 'vue';
import type { StrategyResearch } from '@/api/cryptoStrategy';
import { signedValue, performanceTone } from '@/utils/cryptoSimulation';
import StrategyMetricGrid from './StrategyMetricGrid.vue';
const props = withDefaults(defineProps<{ research?: StrategyResearch | null; backtest?: number | null }>(), { research: null, backtest: null });
const metrics = computed(() => [
  { label: '年化收益率', value: props.research ? signedValue(props.research.cagr_pct) + '%' : '—', color: performanceTone(props.research?.cagr_pct ?? null) },
  { label: '最大回撤', value: props.research ? props.research.max_dd_pct.toFixed(2) + '%' : '—', color: 'text-amber-700 dark:text-amber-400' },
  { label: '回测净收益', value: signedValue(props.backtest), unit: props.backtest == null ? '' : 'USDT' },
  { label: '夏普比率', value: props.research?.sharpe.toFixed(2) ?? '—' },
  { label: 'Calmar 比率', value: props.research?.calmar.toFixed(2) ?? '—' },
]);
</script>
<template>
  <section class="min-w-0 space-y-4">
    <div class="flex flex-wrap items-baseline justify-between gap-2">
      <h3 class="font-semibold">
        历史研究回测
      </h3>
      <span class="text-xs text-muted-foreground">与实际模拟运行结果独立</span>
    </div>
    <template v-if="research || backtest != null">
      <StrategyMetricGrid :metrics="metrics" />
      <div
        v-if="research"
        class="grid grid-cols-2 gap-3 rounded-xl border bg-muted/20 p-4 text-sm"
      >
        <div>
          <p class="text-xs text-muted-foreground">
            回测范围
          </p><p class="mt-1 font-medium">
            {{ research.scope }}
          </p>
        </div>
        <div>
          <p class="text-xs text-muted-foreground">
            评估窗口
          </p><p class="mt-1 font-medium tabular-nums">
            {{ research.eval_minutes }}m
          </p>
        </div>
      </div>
      <p
        v-if="backtest != null"
        class="text-xs text-muted-foreground"
      >
        回测净收益按 1,000 USDT 初始权益计算。
      </p>
    </template>
    <p
      v-else
      class="rounded-xl border p-8 text-center text-sm text-muted-foreground"
    >
      暂无回测数据
    </p>
  </section>
</template>
