<script setup lang="ts">
import { computed } from 'vue';
import type { TrendDashboardResponse } from '@/types/trendFollowing';
import BilingualEnum from '@/components/app/BilingualEnum.vue';
import BilingualLabel from '@/components/app/BilingualLabel.vue';
import { metricHint } from '@/utils/metricHints';
import { formatScore } from '@/utils/quant';
import { regimeTone } from './dashboardFormat';

const props = defineProps<{ trend: TrendDashboardResponse }>();

const score = computed(() => percentage(props.trend.marketScore));
const dimensions = computed(() => Object.entries({ trend: '趋势', breadth: '宽度', risk: '风险' }).map(([key, label]) => {
  const value = props.trend.scoreBreakdown?.[key];
  return { label, value, width: percentage(value) };
}));
function percentage(value?: number | null) {
  return value != null && Number.isFinite(value) ? Math.max(0, Math.min(100, value)) : undefined;
}
</script>

<template>
  <div class="@container">
    <div class="grid grid-cols-[auto_1fr] items-center gap-5 @md:grid-cols-[auto_1fr_1.4fr]">
      <div class="relative grid size-24 place-items-center">
        <svg
          v-if="score !== undefined"
          class="absolute inset-0 size-full -rotate-90 fill-none stroke-[6]"
          viewBox="0 0 100 100"
          aria-hidden="true"
        >
          <circle
            cx="50"
            cy="50"
            r="46"
            class="stroke-muted"
          />
          <circle
            cx="50"
            cy="50"
            r="46"
            class="stroke-current"
            :class="regimeTone(trend.marketRegime)"
            pathLength="100"
            :stroke-dasharray="`${score} 100`"
          />
        </svg>
        <div class="text-center">
          <strong class="block text-2xl font-semibold tracking-tight tabular-nums">{{ formatScore(trend.marketScore, 1) }}</strong>
          <span class="text-xs text-muted-foreground">/ 100</span>
        </div>
      </div>
      <div class="min-w-0">
        <BilingualLabel
          label="marketScore"
          :description="metricHint('trend', 'marketScore')"
          class="mb-1 text-xs text-muted-foreground"
          compact
        />
        <BilingualEnum
          :value="trend.marketRegime"
          size="large"
          :class="regimeTone(trend.marketRegime)"
        />
      </div>
      <div class="col-span-full space-y-2.5 @md:col-span-1">
        <div
          v-for="{ label, value, width } in dimensions"
          :key="label"
          class="flex items-center gap-3 text-xs text-muted-foreground"
        >
          <span class="flex w-14 justify-between">{{ label }} <strong class="tabular-nums text-foreground">{{ formatScore(value, 0) }}</strong></span>
          <span
            v-if="width !== undefined"
            class="h-1.5 flex-1 overflow-hidden rounded-full bg-muted"
            aria-hidden="true"
          >
            <span
              class="block h-full rounded-full bg-indigo-500 dark:bg-indigo-400"
              :style="{ width: `${width}%` }"
            />
          </span>
        </div>
      </div>
    </div>
  </div>
</template>
