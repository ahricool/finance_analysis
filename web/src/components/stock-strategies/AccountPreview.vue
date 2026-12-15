<script setup lang="ts">
import { computed } from 'vue';
import type { Day, Item } from '@/api/stockStrategies';
import { exitRows, legLabel, money, planLabel, positionMetrics, scoreLabel } from '@/utils/stockStrategies';
import { formatFixed, formatPercent } from '@/utils/number';
import StockIdentity from '@/components/stocks/StockIdentity.vue';
import Activity from './Activity.vue';

const props = defineProps<{ item: Item; day: Day; expectedDate?: string }>();
const holdings = computed(() => Object.entries(props.day.payload.positions).map(([code, p]) => ({
  code, p, ...positionMetrics(p, props.day.nav),
})));
const exits = computed(() => exitRows(props.day));
const plan = computed(() => props.day.payload.plan);
const free = computed(() => Math.max(0, props.item.strategy.slots - holdings.value.length));
const queued = computed(() => plan.value.candidates.filter(c => !props.day.payload.positions[c.code] && !plan.value.exits[c.code]?.length));
</script>

<template>
  <div class="mt-4 grid gap-4 rounded-lg border bg-muted/15 p-3 text-sm lg:grid-cols-3 lg:gap-6">
    <Activity
      :day="day"
      :recent="item.recentFills"
      compact
    />
    <section class="min-w-0">
      <h3 class="flex flex-wrap justify-between gap-2 font-semibold">
        当前持仓 · {{ holdings.length }}/{{ item.strategy.slots }}
        <span class="text-xs font-normal text-muted-foreground">现金 {{ money(day.payload.cash) }}</span>
      </h3>
      <p
        v-if="!holdings.length"
        class="mt-2 text-xs text-muted-foreground"
      >
        空仓
      </p>
      <div
        v-for="h in holdings"
        :key="h.code"
        class="mt-2 text-xs"
      >
        <div class="flex flex-wrap items-center gap-2">
          <StockIdentity
            :code="h.code"
            :name="h.p.name"
          /> {{ legLabel(h.p.leg) }}
        </div>
        <div class="mt-1 flex flex-wrap gap-x-3 text-muted-foreground tabular-nums">
          <span>占比 {{ formatPercent(h.weight) }}</span>
          <span :class="h.pnl ? h.pnl > 0 ? 'text-market-up' : 'text-market-down' : ''">浮盈 {{ money(h.pnl, true) }}</span>
          <span v-if="h.stopDistance != null">距 ATR {{ formatPercent(h.stopDistance, { signed: true }) }}</span>
          <span
            v-if="h.p.markDate < day.tradeDate || day.payload.staleCodes.includes(h.code)"
            class="text-destructive"
          >估值截至 {{ h.p.markDate }}</span>
        </div>
      </div>
    </section>
    <section
      class="min-w-0"
      data-testid="strategy-plan-preview"
    >
      <h3
        class="flex flex-wrap justify-between gap-2 font-semibold"
        :class="day.payload.nextIsHistorical || (expectedDate && plan.executionDate <= expectedDate) ? 'text-amber-700 dark:text-amber-400' : ''"
      >
        {{ planLabel(day, expectedDate) }}
        <time class="text-xs font-normal">{{ plan.executionDate }}</time>
      </h3>
      <p class="mt-2 text-xs text-muted-foreground">
        现有空位 {{ free }} · 计划卖出 {{ exits.length }} · 未持有候选 {{ queued.length }}
      </p>
      <p
        v-for="[code, reasons] in exits"
        :key="code"
        class="mt-2 text-xs"
      >
        <strong
          v-if="reasons.some(reason => reason.includes('让位'))"
          class="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-800 dark:text-amber-300"
          data-testid="park-preemption"
        >让位卖出</strong>
        <strong
          v-else
          class="text-amber-700 dark:text-amber-400"
        >待卖</strong> <StockIdentity
          :code="code"
          :name="day.payload.positions[code]?.name"
        /> · {{ reasons.join(' · ') }}
      </p>
      <p
        v-if="plan.status === 'PAUSED'"
        class="mt-2 text-xs text-destructive"
      >
        暂停新增 · 剩余 {{ day.payload.pauseRemaining }} 个开盘
      </p>
      <p
        v-else-if="plan.market?.cashOnly"
        class="mt-2 text-xs"
      >
        股票与 ETF 均暂停新增，已有持仓按退出条件处理
      </p>
      <p
        v-else-if="!free && !exits.length"
        class="mt-2 text-xs text-muted-foreground"
      >
        已满仓，暂无可用买入仓位
      </p>
      <p
        v-else-if="!queued.length"
        class="mt-2 text-xs text-muted-foreground"
      >
        无新增候选
      </p>
      <template v-else>
        <p
          v-for="(c, i) in queued.slice(0, free + exits.length)"
          :key="c.code"
          class="mt-2 text-xs"
        >
          <strong class="text-primary">候选 {{ i + 1 }}</strong> <StockIdentity
            :code="c.code"
            :name="c.name"
          /> {{ legLabel(c.leg) }}
          <span class="mt-0.5 block text-muted-foreground tabular-nums">
            {{ scoreLabel(item.strategy, c) }} · <strong class="text-foreground">{{ formatFixed(c.score) }}</strong>
          </span>
        </p>
        <p class="mt-1 text-xs text-muted-foreground">
          按顺序补位，取决于实际卖出、现金和开盘可成交性。
        </p>
      </template>
    </section>
  </div>
</template>
