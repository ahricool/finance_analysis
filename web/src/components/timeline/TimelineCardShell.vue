<script setup lang="ts">
import { computed } from 'vue';
import type { TimelineItem } from '@/api/timeline';
import { importanceNames, kindLabel, marketLabel, shortDate } from './timelineFormat';

const props = defineProps<{ item: TimelineItem }>();
defineEmits<{ open: [] }>();

const scoreClass = computed(() =>
  props.item.importance === 'critical'
    ? 'bg-destructive/10 text-destructive'
    : props.item.importance === 'high'
      ? 'bg-warning/10 text-warning'
      : 'bg-muted text-muted-foreground',
);
const score = computed(() =>
  typeof props.item.importanceScore === 'number' && props.item.importanceScore > 0
    ? `${props.item.importanceScore}/10`
    : importanceNames[props.item.importance],
);
</script>

<template>
  <div
    role="button"
    tabindex="0"
    data-testid="timeline-item"
    :aria-label="`查看${item.title}`"
    :class="[
      'group relative block w-full min-w-0 overflow-hidden rounded-xl border bg-card p-4 text-left shadow-panel',
      'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 transition duration-150 hover:border-input hover:shadow-md',
    ]"
    @click="$emit('open')"
    @keydown.enter.self.prevent="$emit('open')"
    @keydown.space.self.prevent="$emit('open')"
  >
    <div class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs leading-4 text-muted-foreground">
      <span class="rounded bg-secondary px-1.5 py-0.5 font-medium text-secondary-foreground">{{ kindLabel(item) }}</span>
      <span v-if="item.market">{{ marketLabel(item.market) }}</span>
      <slot name="meta" />
      <span
        class="rounded px-1 py-px font-medium tabular-nums"
        :class="scoreClass"
      >{{ score }}</span>
      <time
        class="ml-auto tabular-nums"
        :datetime="item.eventTime"
      >{{ shortDate(item.eventTime) }}</time>
    </div>
    <div class="mt-2 min-w-0 overflow-hidden">
      <slot />
    </div>
  </div>
</template>
