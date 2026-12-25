<script setup lang="ts">
import type { Metric } from './StrategyPerformanceRow.vue';
defineProps<{ metrics: Metric[] }>();
</script>
<template>
  <dl class="grid min-w-0 grid-cols-2 gap-3 lg:grid-cols-5">
    <div
      v-for="metric in metrics"
      :key="metric.label"
      class="min-w-0 rounded-xl border bg-card p-4"
    >
      <dt class="text-xs text-muted-foreground">
        {{ metric.label }}
      </dt>
      <dd
        :class="metric.color"
        class="mt-2 break-words text-xl font-semibold tracking-tight tabular-nums"
      >
        {{ metric.value }} <span
          v-if="metric.unit"
          class="text-xs font-normal text-muted-foreground"
        >{{ metric.unit }}</span>
      </dd>
      <p
        v-if="metric.hint"
        class="mt-2 text-xs text-muted-foreground"
      >
        {{ metric.hint }}
      </p>
    </div>
  </dl>
</template>
