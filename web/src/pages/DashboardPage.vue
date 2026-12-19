<script setup lang="ts">
import { formatRank } from '@/utils/rank';
import StockLink from '@/components/stocks/StockLink.vue';
import { computed } from 'vue';
import { RouterLink } from 'vue-router';
import { Activity, ArrowUpRight, Clock3, Layers3, Repeat2 } from 'lucide-vue-next';
import { useMarketDashboard } from '@/composables/useMarketDashboard';
import { useCurrentTime } from '@/composables/useCurrentTime';
import MarketStructureCard from '@/components/dashboard/MarketStructureCard.vue';
import DashboardState from '@/components/dashboard/DashboardState.vue';
import StrategyChanges from '@/components/dashboard/StrategyChanges.vue';
import { feedSummary, upcomingEvents } from '@/components/dashboard/dashboardFormat';
import BilingualLabel from '@/components/app/BilingualLabel.vue';
import PageHeader from '@/components/layout/PageHeader.vue';
import MarketRegime from '@/components/dashboard/MarketRegime.vue';
import TrendDistribution from '@/components/dashboard/TrendDistribution.vue';
import { importanceNames, kindLabel, marketLabel, sessionLabel } from '@/components/timeline/timelineFormat';
import { formatDateTimeInDisplayTimezone, getDisplayTimezone } from '@/utils/format';
import { formatScore } from '@/utils/quant';

const { markets, latest, upcoming } = useMarketDashboard();
const now = useCurrentTime();
const nextEvents = computed(() => upcomingEvents(upcoming.data?.items ?? [], now.value));
</script>

<template>
  <div
    class="page-shell"
    data-testid="market-dashboard"
  >
    <PageHeader
      title="市场动态"
      en="Market Intelligence"
      description="查看 A 股与美股的市场状态、重要事件和策略变化。"
    >
      <template #actions>
        <div class="flex items-center gap-2 text-xs text-muted-foreground">
          <Clock3 class="size-4" />
          {{ getDisplayTimezone() === 'Asia/Shanghai' ? '北京时间' : '美东时间' }}
          <time class="font-medium text-foreground">{{ formatDateTimeInDisplayTimezone(now.toISOString()) }}</time>
        </div>
      </template>
    </PageHeader>

    <section aria-label="Market Structure">
      <h2 class="mb-3 flex items-center gap-2 font-semibold">
        <Layers3 class="size-4.5 text-muted-foreground" />
        <BilingualLabel
          label="marketStructure"
          inline
        />
      </h2>
      <div class="grid gap-4 md:grid-cols-2">
        <div
          v-for="entry in markets"
          :key="entry.market"
          class="surface-card p-4 sm:p-5"
        >
          <div class="mb-4 flex items-center justify-between gap-2">
            <h3 class="flex items-center gap-2 font-semibold">
              {{ marketLabel(entry.market) }}
              <span class="rounded bg-secondary px-1.5 py-0.5 text-[11px] font-semibold text-secondary-foreground">{{ entry.market }}</span>
            </h3>
            <time class="text-xs text-muted-foreground">{{ entry.structure.data?.tradeDate }}</time>
          </div>
          <DashboardState
            :state="entry.structure"
            :empty="!entry.structure.data"
            empty-message="暂无今日市场结构快照（非交易日或尚未生成）"
            @retry="entry.structure.refresh"
          >
            <MarketStructureCard
              v-if="entry.structure.data"
              :snapshot="entry.structure.data"
            />
          </DashboardState>
          <TrendDistribution
            v-if="entry.trend.data?.features?.lifecycleCounts"
            :counts="entry.trend.data.features.lifecycleCounts"
            :date="entry.trend.data.tradeDate"
            :fragile="entry.trend.data.features.highFragilityCount"
          />
        </div>
      </div>
    </section>

    <section aria-label="市场环境">
      <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 class="flex items-center gap-2 font-semibold">
          <Activity class="size-4.5 text-muted-foreground" />
          <BilingualLabel
            label="marketRegimeSection"
            inline
          />
        </h2>
        <span class="text-xs text-muted-foreground">趋势跟踪 · 最新交易日</span>
      </div>
      <div class="grid gap-4 md:grid-cols-2">
        <div
          v-for="entry in markets"
          :key="entry.market"
          class="surface-card p-4 sm:p-5"
        >
          <div class="mb-3 flex items-center justify-between gap-2">
            <h3 class="font-semibold">
              {{ marketLabel(entry.market) }}
            </h3>
            <span
              v-if="entry.trend.data"
              class="text-xs tabular-nums text-muted-foreground"
            >数据日期 {{ entry.trend.data.tradeDate }}</span>
          </div>
          <DashboardState
            :state="entry.trend"
            :empty="!entry.trend.data"
            @retry="entry.trend.refresh"
          >
            <MarketRegime
              v-if="entry.trend.data"
              :trend="entry.trend.data"
            />
          </DashboardState>
        </div>
      </div>
    </section>

    <section aria-label="策略变化">
      <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 class="flex items-center gap-2 font-semibold">
          <Repeat2 class="size-4.5 text-muted-foreground" />
          <BilingualLabel
            label="strategyChanges"
            inline
          />
        </h2>
        <p class="text-xs text-muted-foreground">
          <BilingualLabel
            label="whatsChanged"
            inline
          /> · 最新交易日与前一交易日对比
        </p>
      </div>
      <div class="grid gap-4 md:grid-cols-2">
        <div
          v-for="entry in markets"
          :key="entry.market"
          class="surface-card space-y-4 p-4 sm:p-5"
        >
          <div>
            <RouterLink
              :to="{ path: '/research/etf-rotation', query: { market: entry.market } }"
              class="mb-3 flex items-center justify-between text-sm font-semibold hover:text-brand"
            >
              {{ marketLabel(entry.market) }} · ETF 动量轮动 <ArrowUpRight class="size-4" />
            </RouterLink>
            <DashboardState
              :state="entry.etf"
              :empty="!entry.etf.data"
              @retry="entry.etf.refresh"
            >
              <StrategyChanges
                :etf="entry.etf.data"
                :market="entry.market"
              />
            </DashboardState>
          </div>
          <div class="border-t pt-4">
            <RouterLink
              :to="{ path: '/research/trend-following', query: { market: entry.market } }"
              class="mb-3 flex items-center justify-between text-sm font-semibold hover:text-brand"
            >
              {{ marketLabel(entry.market) }} · 趋势跟踪 <ArrowUpRight class="size-4" />
            </RouterLink>
            <DashboardState
              :state="entry.trend"
              :empty="!entry.trend.data"
              @retry="entry.trend.refresh"
            >
              <StrategyChanges
                :trend="entry.trend.data"
                :market="entry.market"
              />
            </DashboardState>
          </div>
        </div>
      </div>
    </section>

    <div class="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
      <section
        aria-label="Latest"
        class="surface-card p-4 sm:p-5"
      >
        <div class="mb-3 flex flex-wrap items-baseline justify-between gap-3 border-b pb-3">
          <h2 class="text-lg font-semibold">
            <BilingualLabel
              zh="最新动态"
              en="Latest"
            />
          </h2>
          <span class="shrink-0 text-xs text-muted-foreground">按事件时间倒序 · 含未来事件</span>
        </div>
        <DashboardState
          :state="latest"
          :empty="!latest.data?.items.length"
          @retry="latest.refresh"
        >
          <div
            class="max-h-[480px] overflow-y-auto pr-2"
            tabindex="0"
            aria-label="最新动态列表"
          >
            <RouterLink
              v-for="item in latest.data?.items"
              :key="item.id"
              to="/timeline"
              class="group block border-b px-2 py-4 transition-colors hover:bg-muted/40"
              data-testid="dashboard-feed-item"
            >
              <div class="flex items-center justify-between gap-3 text-xs text-muted-foreground">
                <span class="min-w-0 truncate">{{ formatDateTimeInDisplayTimezone(item.eventTime) }} · {{ kindLabel(item) }} · {{ marketLabel(item.market) }}</span>
                <span
                  class="shrink-0"
                  :class="item.importance === 'critical' ? 'text-destructive' : 'text-muted-foreground'"
                >{{ item.importanceScore ? `${item.importanceScore}/10` : importanceNames[item.importance] }}</span>
              </div>
              <h3 class="mt-2 truncate text-base font-semibold leading-snug group-hover:text-primary">
                {{ item.title }}
              </h3>
              <p
                v-if="feedSummary(item)"
                class="mt-1 truncate text-sm text-muted-foreground"
              >
                {{ feedSummary(item) }}
              </p>
              <div
                v-if="item.relatedSymbols.length"
                class="mt-2 flex gap-3 text-xs"
              >
                <span class="text-muted-foreground"><StockLink
                  v-for="symbol in item.relatedSymbols.slice(0, 4)"
                  :key="symbol"
                  :code="symbol"
                  :market="item.market"
                  class="mr-2"
                /></span>
              </div>
            </RouterLink>
          </div>
        </DashboardState>
        <RouterLink
          to="/timeline"
          class="mt-4 inline-flex items-center gap-1 text-sm font-medium text-brand hover:underline"
        >
          查看全部动态 <ArrowUpRight class="size-4" />
        </RouterLink>
      </section>

      <section
        aria-label="What's Next"
        class="surface-card p-4 sm:p-5"
      >
        <div class="flex flex-wrap items-baseline justify-between gap-3">
          <h2 class="text-lg font-semibold">
            <BilingualLabel
              zh="接下来"
              en="What's Next"
            />
          </h2><span class="shrink-0 text-xs text-muted-foreground">未来7天 · 时间倒序</span>
        </div>
        <DashboardState
          :state="upcoming"
          @retry="upcoming.refresh"
        >
          <p
            v-if="!nextEvents.length"
            class="py-6 text-sm text-muted-foreground"
          >
            未来7天暂无财报或宏观事件
          </p>
          <RouterLink
            v-for="item in nextEvents"
            :key="item.id"
            to="/timeline"
            class="block border-b py-3 hover:bg-muted/30"
          >
            <div class="flex justify-between gap-3 text-xs text-muted-foreground">
              <span class="min-w-0 truncate">{{ formatDateTimeInDisplayTimezone(item.eventTime) }} {{ sessionLabel(item.detailPayload.marketSession) }}</span><span
                class="shrink-0"
                :class="item.importance === 'critical' ? 'text-destructive' : ''"
              >{{ importanceNames[item.importance] }}</span>
            </div>
            <p class="mt-1.5 truncate text-sm font-medium">
              {{ item.title }}
            </p>
          </RouterLink>
        </DashboardState>
        <RouterLink
          to="/timeline"
          class="mt-4 inline-flex items-center gap-1 text-sm font-medium text-brand hover:underline"
        >
          查看事件时间线 <ArrowUpRight class="size-4" />
        </RouterLink>
      </section>
    </div>

    <section
      aria-label="Model Pulse"
      class="surface-card p-4 sm:p-5"
    >
      <h2 class="text-lg font-semibold">
        <BilingualLabel
          zh="模型研究信号"
          en="Model Pulse"
        />
      </h2>
      <div class="mt-4 grid grid-cols-1 divide-y md:grid-cols-2 md:divide-x md:divide-y-0">
        <div
          v-for="entry in markets"
          :key="entry.market"
          class="min-w-0 py-4 first:pt-0 last:pb-0 md:py-0 md:first:pr-5 md:last:pl-5"
        >
          <RouterLink
            :to="{ path: '/research/quant', query: { market: entry.market } }"
            class="flex items-center justify-between text-sm font-semibold"
          >
            {{ marketLabel(entry.market) }} · Quant <ArrowUpRight class="size-4" />
          </RouterLink>
          <DashboardState
            :state="entry.signals"
            :empty="!entry.signals.data?.items.length"
            @retry="entry.signals.refresh"
          >
            <p class="my-3 text-xs text-muted-foreground">
              {{ entry.signals.data?.tradeDate }} · Research Signal · Top 3
            </p>
            <RouterLink
              v-for="item in entry.signals.data?.items.slice(0, 3)"
              :key="item.code"
              :to="{ path: '/research/quant', query: { market: entry.market } }"
              class="flex items-center gap-3 py-2 text-sm"
            >
              <span class="text-xs tabular-nums text-muted-foreground">{{ formatRank(item.universeRank, item.rankTotal) }}</span><StockLink
                class="min-w-0 flex-1"
                :code="item.code"
                :name="item.name"
                :market="entry.market"
                :context="{ tradeDate: item.tradeDate }"
              /><span class="tabular-nums">{{ formatScore(item.finalScore) }}</span>
            </RouterLink>
          </DashboardState>
        </div>
      </div>
    </section>
  </div>
</template>
