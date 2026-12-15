<script setup lang="ts">
import { computed } from 'vue';
import type { Day, Detail, Item, Market } from '@/api/stockStrategies';
import { dailyPnl, money } from '@/utils/stockStrategies';
import { formatFixed, formatPercent } from '@/utils/number';
import { formatDateTime } from '@/utils/format';

const props = defineProps<{ account: Item | Detail; market: Market }>();
const day = computed<Day | null>(() => props.account.latest);
const pnl = computed(() => dailyPnl(day.value));
const source = computed(() => {
  const s = props.account.strategy;
  if (s.rawDb) return '日线自算';
  return ['ma', 'momentum'].includes(s.family) ? '本地日线' : '日线与正式面板';
});
</script>

<template>
  <div class="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-xs text-muted-foreground tabular-nums">
    <span>当日盈亏 <strong :class="pnl ? pnl > 0 ? 'text-market-up' : 'text-market-down' : 'text-foreground'">{{ money(pnl, true) }} {{ market === 'CN' ? 'CNY' : 'USD' }}</strong></span>
    <span>胜率 <b class="text-foreground">{{ formatPercent(day?.payload?.winRate) }}</b> · 平仓 {{ day?.payload?.closedRounds ?? '—' }} 笔</span>
    <span>年化换手 <b class="text-foreground">{{ day?.payload?.annualTurnover == null ? '—' : formatFixed(day.payload.annualTurnover, { digits: 1 }) + '×' }}</b></span>
    <span>{{ source }} · 最后结算 {{ day?.tradeDate ?? '尚未结算' }}</span>
    <span v-if="day?.payload?.computedAt">计算于 {{ formatDateTime(day.payload.computedAt) }}{{ day.payload.replayed ? ' · 补算' : '' }}</span>
    <span
      v-if="day?.payload?.staleCodes.length"
      class="text-destructive"
    >含过期估值</span>
  </div>
</template>
