<script setup lang="ts">
import { Button } from '@/components/ui/button';
import { periods, type ChartPeriod } from './state';
const period = defineModel<ChartPeriod>({ required: true });
</script>
<template>
  <div
    class="grid w-full grid-cols-4 items-center gap-0.5 sm:flex sm:w-auto sm:flex-wrap rounded-lg bg-muted p-1"
    role="group"
    aria-label="K 线周期"
  >
    <Button
      v-for="[value, label] in periods"
      :key="value"
      size="sm"
      class="h-8 px-1 text-xs sm:h-7 sm:px-2 text-muted-foreground aria-pressed:bg-card aria-pressed:font-semibold aria-pressed:text-brand aria-pressed:shadow-xs"
      :variant="period === value ? 'secondary' : 'ghost'"
      :aria-pressed="period === value"
      @click="period = value"
    >
      {{ label }}
    </Button>
  </div>
</template>
