<script setup lang="ts">
import { ref } from 'vue';
import { DialogHeader, DialogTitle, DialogDescription } from '@/components/ui/dialog';
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs';
import { Badge } from '@/components/ui/badge';
import TradeAlertSwitch from '@/components/market-data/TradeAlertSwitch.vue';
import StrategyMetadataSummary, { type StrategyMetadataLike } from './StrategyMetadataSummary.vue';
import StrategyRulesPanel, { type StrategyRuleItem } from './StrategyRulesPanel.vue';
import StrategyMetricGrid from './StrategyMetricGrid.vue';
import type { Metric } from './StrategyPerformanceRow.vue';

defineProps<{
  strategyKey: string;
  name: string;
  description: string;
  status: string;
  failed?: boolean;
  market?: 'CN' | 'US';
  metadata?: StrategyMetadataLike | null;
  fallbackDescription?: string;
  version?: string;
  rules?: StrategyRuleItem[];
  metrics: Metric[];
}>();
const tab = ref('overview');
</script>

<template>
  <DialogHeader class="max-h-[42dvh] shrink-0 overflow-y-auto p-4 pr-14 text-left sm:p-6 sm:pr-16">
    <DialogTitle class="flex flex-wrap items-center gap-2 text-xl">
      {{ name }}
      <Badge :variant="failed ? 'destructive' : 'secondary'">
        {{ status }}
      </Badge>
    </DialogTitle>
    <div
      v-if="$slots.actions"
      class="flex flex-wrap items-center gap-2 text-xs"
    >
      <slot name="actions" />
    </div>
    <DialogDescription>{{ description }}</DialogDescription>
    <StrategyMetadataSummary
      :strategy-key="strategyKey"
      :metadata="metadata"
      :fallback-description="fallbackDescription"
      :version="version"
    />
  </DialogHeader>
  <slot name="notice" />
  <Tabs
    v-model="tab"
    class="flex min-h-0 min-w-0 flex-1 flex-col gap-0"
  >
    <div class="shrink-0 overflow-x-auto border-b px-4 pb-3 sm:px-6">
      <TabsList
        class="h-auto w-full flex-wrap justify-start max-sm:[&>button]:px-2 max-sm:[&>button]:text-xs"
        data-testid="simulation-detail-tabs"
      >
        <TabsTrigger value="overview">
          概览
        </TabsTrigger>
        <TabsTrigger value="positions">
          {{ market ? '持仓与计划' : '当前持仓' }}
        </TabsTrigger>
        <TabsTrigger value="trades">
          最近交易
        </TabsTrigger>
        <TabsTrigger
          v-if="$slots.ledger"
          value="ledger"
        >
          每日账本
        </TabsTrigger>
        <TabsTrigger value="research">
          历史回测
        </TabsTrigger>
        <TabsTrigger value="rules">
          策略规则
        </TabsTrigger>
        <TabsTrigger value="settings">
          提醒设置
        </TabsTrigger>
      </TabsList>
    </div>
    <TabsContent
      :key="tab"
      :value="tab"
      class="m-0 min-h-0 min-w-0 flex-1 space-y-4 overflow-y-auto overscroll-contain p-4 sm:p-6 [scrollbar-gutter:stable]"
    >
      <template v-if="tab === 'overview'">
        <slot name="status" />
        <StrategyMetricGrid :metrics="metrics" />
        <slot name="overview" />
      </template>
      <StrategyRulesPanel
        v-else-if="tab === 'rules'"
        :strategy-key="strategyKey"
        :metadata="metadata"
        :rules="rules"
        :fallback-description="fallbackDescription"
      >
        <template #footer>
          <slot name="rules-footer" />
        </template>
      </StrategyRulesPanel>
      <section
        v-else-if="tab === 'settings'"
        class="space-y-3 rounded-xl border bg-card p-4"
      >
        <h3 class="font-semibold">
          开平仓消息通知
        </h3>
        <TradeAlertSwitch :venue="{ strategy: strategyKey, market }" />
      </section>
      <slot
        v-else
        :name="tab"
      />
    </TabsContent>
  </Tabs>
</template>
