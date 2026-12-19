<script setup lang="ts">
import StockLink from '@/components/stocks/StockLink.vue';
import type { ETFRankingResponse } from '@/types/etfRotation';
import type { TrendDashboardResponse } from '@/types/trendFollowing';
import { computed } from 'vue';
import BilingualEnum from '@/components/app/BilingualEnum.vue';
import { etfHighlights, regimeTone } from './dashboardFormat';
const props = defineProps<{ etf?: ETFRankingResponse | null; trend?: TrendDashboardResponse | null; market: 'CN' | 'US' }>();
const changes = computed(() => props.etf?.changes ?? props.trend?.changes);
const rows = computed(() => props.etf ? etfHighlights(props.etf.changes) : props.trend?.changes.highlights ?? []);
const regime = computed(() => props.etf?.marketSnapshot?.regime ?? props.trend?.marketRegime);
const counts = computed(() => props.etf ? [
  { label: '新增买入', value: 'BUY', count: props.etf.changes?.newBuys.length ?? 0 },
  { label: '新增退出', value: 'EXIT', count: props.etf.changes?.newExits.length ?? 0 },
  { label: '排名变化', value: null, count: props.etf.changes?.rankMovers.length ?? 0 },
] : (['CANDIDATE', 'TRENDING', 'WEAKENING', 'BROKEN'] as const).map(state => ({
  label: null as string | null,
  value: state,
  count: props.trend?.changes.stateCounts[state] ?? 0,
})));
</script>

<template>
  <div class="mb-3 flex items-center justify-between gap-2 text-xs">
    <span class="text-muted-foreground">{{ etf?.tradeDate ?? trend?.tradeDate }} <template v-if="changes?.previousTradeDate">较 {{ changes.previousTradeDate }}</template></span>
    <BilingualEnum
      :value="regime"
      size="badge"
      :class="regimeTone(regime)"
    />
  </div>
  <template v-if="changes?.previousTradeDate">
    <div class="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
      <span
        v-for="(row, index) in counts"
        :key="row.value ?? row.label ?? index"
      >
        <template v-if="row.value">
          <BilingualEnum
            :value="row.value"
            size="inline"
          />
        </template>
        <template v-else>{{ row.label }}</template>
        <strong class="ml-1 text-foreground">{{ row.count }}</strong>
      </span>
    </div>
    <div
      v-for="row in rows"
      :key="row.code"
      class="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 py-2 text-sm"
    >
      <StockLink
        :code="row.code"
        :name="row.name"
        :market="market"
        :context="{ tradeDate: etf?.tradeDate ?? trend?.tradeDate }"
      />
      <span class="inline-flex shrink-0 items-center gap-1 text-xs text-muted-foreground">
        <BilingualEnum
          :value="'previousAction' in row ? row.previousAction : row.previousState"
          size="badge"
        />
        →
        <strong
          :class="['EXIT', 'BROKEN'].includes('currentAction' in row ? row.currentAction ?? '' : row.currentState ?? '') ? 'text-market-down' : 'text-foreground'"
        >
          <BilingualEnum
            :value="'currentAction' in row ? row.currentAction : row.currentState"
            size="badge"
          />
        </strong>
      </span>
    </div>
    <p
      v-if="!rows.length"
      class="text-sm text-muted-foreground"
    >
      暂无重点状态变化
    </p>
  </template>
  <p
    v-else
    class="text-sm text-muted-foreground"
  >
    暂无上一交易日对比数据
  </p>
</template>
