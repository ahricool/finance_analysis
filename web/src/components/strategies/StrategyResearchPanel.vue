<script setup lang="ts">
import StrategyMetricGrid from './StrategyMetricGrid.vue';
import type { Metric } from './StrategyPerformanceRow.vue';

defineProps<{ metrics: Metric[]; available?: boolean }>();
</script>

<template>
  <section class="min-w-0 space-y-4">
    <div class="flex flex-wrap items-baseline justify-between gap-2">
      <h3 class="font-semibold">
        历史研究回测
      </h3>
      <span class="text-xs text-muted-foreground">与模拟账户收益独立</span>
    </div>
    <template v-if="metrics.length || available">
      <StrategyMetricGrid
        v-if="metrics.length"
        :metrics="metrics"
      />
      <slot />
    </template>
    <slot
      v-else
      name="empty"
    >
      <p class="rounded-xl border p-8 text-center text-sm text-muted-foreground">
        暂无回测数据
      </p>
    </slot>
  </section>
</template>
