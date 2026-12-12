<script setup lang="ts">
export interface Metric { label: string; value: string; color?: string; unit?: string; hint?: string }
defineProps<{ metrics: Metric[] }>();
</script>

<template>
  <article class="min-w-0 overflow-hidden rounded-xl border bg-card shadow-sm">
    <div class="grid items-center gap-5 p-4 sm:p-5 xl:grid-cols-[minmax(12rem,1fr)_minmax(0,3fr)]">
      <header class="min-w-0 space-y-1.5">
        <slot name="identity" />
      </header>
      <dl
        v-if="metrics.length"
        class="grid grid-cols-2 gap-x-3 gap-y-4 tabular-nums sm:grid-cols-5"
      >
        <div
          v-for="(metric, index) in metrics"
          :key="metric.label"
        >
          <dt
            class="metric-label"
            :aria-description="metric.hint"
          >
            {{ metric.label }}
          </dt>
          <dd :class="[index === 0 ? 'metric-primary' : 'metric-value', metric.color]">
            {{ metric.value }}<small
              v-if="metric.unit"
              class="ml-1 text-xs font-normal"
            >{{ metric.unit }}</small>
          </dd>
        </div>
      </dl>
      <slot
        v-else
        name="empty"
      />
    </div>
    <slot />
  </article>
</template>

<style scoped>
.metric-label { color: hsl(var(--muted-foreground)); font-size: 0.75rem; }
.metric-value, .metric-primary { margin-top: 0.25rem; font-weight: 600; letter-spacing: -0.035em; overflow-wrap: anywhere; }
.metric-value { font-size: clamp(1rem, 1.35vw, 1.375rem); }
.metric-primary { font-size: clamp(1.25rem, 1.65vw, 1.625rem); }
</style>
