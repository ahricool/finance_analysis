<script setup lang="ts">
import type { StrategyResearch } from '@/api/cryptoStrategy';
defineProps<{ windows?: StrategyResearch['windows_3_5_10d'] }>();
const modes = { flexible: '灵活', fixed_1x: '固定 1×' } as const;
const pct = (value: number) => value.toFixed(2) + '%';
</script>
<template>
  <div
    v-if="windows"
    class="grid gap-2 sm:grid-cols-3"
  >
    <section
      v-for="day in [3, 5, 10]"
      :key="day"
      class="rounded-lg border p-3 text-xs"
    >
      <h4 class="font-semibold">
        {{ day }}日收益 / 最大回撤
      </h4>
      <dl
        v-for="(label, mode) in modes"
        :key="mode"
        class="mt-2 space-y-1 tabular-nums"
      >
        <template v-if="windows[mode]?.[day]">
          <dt class="font-medium">
            {{ label }} · 尾窗
          </dt>
          <dd>{{ pct(windows[mode][day].trailing.return_pct) }} / {{ pct(windows[mode][day].trailing.max_dd_pct) }}</dd>
          <dt class="text-muted-foreground">
            滚动中位 · {{ windows[mode][day].rolling.count }} 窗
          </dt>
          <dd>{{ pct(windows[mode][day].rolling.return_pct.median) }} / {{ pct(windows[mode][day].rolling.max_dd_pct.median) }}</dd>
          <dt class="text-muted-foreground">
            滚动最差
          </dt>
          <dd>{{ pct(windows[mode][day].rolling.return_pct.min) }} / {{ pct(windows[mode][day].rolling.max_dd_pct.max) }}</dd>
        </template>
      </dl>
    </section>
  </div>
</template>
