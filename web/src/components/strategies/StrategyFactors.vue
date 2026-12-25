<script setup lang="ts">
import { RouterLink } from 'vue-router';
import type { StrategyFactor } from '@/api/performance';
defineProps<{ factors?: StrategyFactor[] }>();
</script>

<template>
  <section
    v-if="factors?.length"
    class="flex flex-wrap items-center gap-2 rounded-xl border bg-card p-4"
  >
    <h2 class="mr-2 text-sm font-semibold">
      核心因子构成
    </h2>
    <RouterLink
      v-for="factor in factors"
      :key="factor.key"
      :to="{ path: '/strategies/factors', query: { market: factor.market, factor: factor.key } }"
      :aria-label="factor.name + ' · ' + factor.formula"
      class="rounded-full bg-muted px-3 py-1 text-xs hover:text-brand"
    >
      {{ factor.name }}
    </RouterLink>
  </section>
</template>
