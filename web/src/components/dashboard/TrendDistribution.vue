<script setup lang="ts">
import { computed } from 'vue';
import BilingualEnum from '@/components/app/BilingualEnum.vue';
import BilingualLabel from '@/components/app/BilingualLabel.vue';
import { metricHint } from '@/utils/metricHints';

const props = defineProps<{ counts: Record<string, number>; date: string; fragile: number | null }>();
const colors: Record<string, string> = {
  IGNITION: 'bg-cyan-500',
  EMERGING: 'bg-sky-500',
  EXPANSION: 'bg-blue-600 dark:bg-blue-500',
  MATURE: 'bg-indigo-500 dark:bg-indigo-400',
  EXHAUSTION: 'bg-amber-500',
  BROKEN: 'bg-slate-400',
};
const stages = computed(() => Object.entries(props.counts).map(([key, count]) => ({
  key, count, color: colors[key.toUpperCase()] ?? 'bg-muted-foreground',
})));
</script>

<template>
  <div class="@container mt-4 space-y-3 border-t pt-4 text-xs text-muted-foreground">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <p class="font-medium">
        趋势概览 · {{ date }}
      </p>
      <span class="inline-flex items-center gap-1.5">
        <BilingualLabel
          label="highFragilityTrends"
          :description="metricHint('trend', 'highFragilityTrends')"
          compact
        />
        <strong class="text-foreground">{{ fragile ?? '—' }}</strong>
      </span>
    </div>
    <div
      v-if="stages.some(stage => stage.count > 0)"
      class="flex h-2 overflow-hidden rounded-full"
      aria-hidden="true"
    >
      <span
        v-for="stage in stages"
        :key="stage.key"
        :class="stage.color"
        :style="{ flexGrow: stage.count }"
      />
    </div>
    <div class="grid grid-cols-3 gap-x-2 gap-y-2 @lg:flex @lg:flex-wrap @lg:justify-between">
      <span
        v-for="stage in stages"
        :key="stage.key"
        class="inline-flex items-center gap-1"
      >
        <span :class="['size-2 shrink-0 rounded-sm', stage.color]" />
        <BilingualEnum
          :value="stage.key"
          compact
        />
        <strong class="tabular-nums text-foreground">{{ stage.count }}</strong>
      </span>
    </div>
  </div>
</template>
