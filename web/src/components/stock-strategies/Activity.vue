<script setup lang="ts">
import { computed } from 'vue';
import type { Day, RecentFill } from '@/api/stockStrategies';
import { legLabel, money, recentTrades } from '@/utils/stockStrategies';
import StockIdentity from '@/components/stocks/StockIdentity.vue';

const props = defineProps<{ day: Day; recent?: RecentFill[]; compact?: boolean }>();
const trades = computed(() => recentTrades(props.day, props.recent));
const visible = computed(() => props.compact
  ? trades.value.filter(f => f.tradeDate === trades.value[0]?.tradeDate)
  : trades.value);
</script>

<template>
  <section
    class="min-w-0"
    data-testid="strategy-activity"
  >
    <h3 class="flex flex-wrap items-center justify-between gap-2 font-semibold">
      {{ !compact && recent ? '持仓变化 · 近 20 个结算日最近 10 笔' : '持仓变化' }}
      <span class="text-xs font-normal text-muted-foreground">{{ day.tradeDate }} · {{ day.payload.fills.length ? `成交 ${day.payload.fills.length} 笔` : '无成交' }}</span>
    </h3>
    <p
      v-if="!trades.length"
      class="mt-2 text-xs text-muted-foreground"
    >
      {{ recent ? '近 20 个结算日无成交' : '本次结算无成交' }}
    </p>
    <p
      v-else-if="compact && !day.payload.fills.length"
      class="mt-2 text-xs text-muted-foreground"
    >
      最近成交 · {{ trades[0]?.tradeDate }}
    </p>
    <div :class="compact ? 'space-y-2' : 'grid gap-x-6 md:grid-cols-2'">
      <article
        v-for="fill in visible"
        :key="fill.tradeDate + ':' + fill.action + ':' + fill.code"
        class="mt-2 min-w-0 text-xs leading-relaxed"
        :class="compact ? '' : 'border-t pt-2'"
      >
        <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
          <time
            v-if="!compact"
            class="text-muted-foreground"
          >{{ fill.tradeDate }}</time>
          <span
            class="rounded px-1.5 py-0.5 font-medium"
            :class="fill.action === 'BUY' ? 'bg-primary/10 text-primary' : 'bg-amber-500/10 text-amber-800 dark:text-amber-300'"
          >
            {{ fill.action === 'BUY' ? '买入' : '卖出' }}
          </span>
          <StockIdentity
            :code="fill.code"
            :name="fill.name"
          />
          <span
            v-if="fill.leg"
            class="text-muted-foreground"
          >{{ legLabel(fill.leg) }}</span>
          <span
            v-if="fill.pnl != null"
            class="tabular-nums"
            :class="fill.pnl > 0 ? 'text-market-up' : fill.pnl < 0 ? 'text-market-down' : ''"
          >已实现 {{ money(fill.pnl, true) }}</span>
        </div>
        <p
          v-if="!compact"
          class="mt-1 text-muted-foreground tabular-nums"
        >
          {{ fill.quantity.toLocaleString('zh-CN', { maximumFractionDigits: 4 }) }} 股 × {{ fill.price.toFixed(4) }} · 成交额 {{ money(fill.amount) }} · 信号 {{ fill.signalDate }}
        </p>
        <p class="mt-0.5 break-words text-muted-foreground">
          {{ fill.reasons.join(' · ') }}
        </p>
      </article>
    </div>
    <p
      v-for="block in day.payload.blocked"
      :key="block.action + ':' + block.code"
      class="mt-2 text-xs text-destructive"
    >
      {{ block.action === 'SELL' ? '卖出' : '买入' }}受阻 · <StockIdentity
        :code="block.code"
        :name="block.name ?? day.payload.positions[block.code]?.name"
      /> · {{ block.reason }}
    </p>
  </section>
</template>
