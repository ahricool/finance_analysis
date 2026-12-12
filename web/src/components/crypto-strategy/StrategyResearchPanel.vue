<script setup lang="ts">
import { computed } from 'vue';
import type { StrategyResearch } from '@/api/cryptoStrategy';
import { researchMetrics } from '@/utils/strategyResearch';
import ResearchWindows from './ResearchWindows.vue';
import StrategyMetricGrid from './StrategyMetricGrid.vue';
const props = withDefaults(defineProps<{ research?: StrategyResearch | null; backtest?: number | null }>(), { research: null, backtest: null });
const metrics = computed(() => researchMetrics(props.research));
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
      <ResearchWindows :windows="research?.windows_3_5_10d" />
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
