<script setup lang="ts">
import { ref } from 'vue';
import { SlidersHorizontal } from 'lucide-vue-next';
import { Switch } from '@/components/ui/switch';
import type { Environment } from '@/api/cryptoStrategy';
import StrategySelect from './StrategySelect.vue';

defineProps<{ environment: Environment; heading: string; enabled: boolean; disabled: boolean; status: string; liquidating?: boolean }>();
defineEmits<{ change: [enabled: boolean]; strategyChanged: [] }>();
const selector = ref<InstanceType<typeof StrategySelect>>();
defineExpose({ refresh: () => selector.value?.refresh() });
</script>

<template>
  <section class="flex min-w-0 flex-col gap-3 rounded-xl border bg-card p-4">
    <div class="flex items-center justify-between gap-4">
      <h2 class="flex items-center gap-2 text-base font-semibold">
        <SlidersHorizontal
          class="size-4 text-muted-foreground"
          aria-hidden="true"
        />
        {{ heading }}
      </h2>
      <Switch
        :aria-label="heading"
        :data-testid="environment + '-trading-switch'"
        :model-value="enabled"
        :disabled="disabled || (!enabled && !selector?.canEnable)"
        @update:model-value="$emit('change', $event)"
      />
    </div>
    <p
      class="flex items-center gap-2 text-xs text-muted-foreground"
      :data-testid="environment + '-switch-status'"
      role="status"
    >
      <span :class="['size-2 shrink-0 rounded-full', enabled ? 'bg-brand' : 'bg-muted-foreground/50']" />
      {{ status }}
    </p>
    <StrategySelect
      ref="selector"
      :environment="environment"
      :disabled="liquidating"
      @changed="$emit('strategyChanged')"
    />
    <slot />
    <details class="mt-auto border-t pt-3 text-xs text-muted-foreground">
      <summary class="cursor-pointer font-medium">
        控制说明
      </summary>
      <p class="mt-2 leading-relaxed">
        开启前须空仓且无挂单。开仓、减仓和保护止损跟随所选策略模型。
      </p>
    </details>
  </section>
</template>
