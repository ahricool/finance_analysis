<script setup lang="ts">
import { formatDateTime } from '@/utils/format';
import { onMounted, ref } from 'vue';
import { loadCatalog, usdt, type Catalog } from '@/api/cryptoStrategy';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { getParsedApiError, type ParsedApiError } from '@/api/error';

const catalog = ref<Catalog>();
const error = ref<ParsedApiError | null>(null);
async function load() {
  try { catalog.value = await loadCatalog(); error.value = null; }
  catch (e) { error.value = getParsedApiError(e); }
}
onMounted(load);
</script>

<template>
  <main class="space-y-5 py-6">
    <h1 class="text-3xl font-semibold">
      Strategy
    </h1>
    <p class="text-sm text-muted-foreground">
      Paper Trade 与 Live Trade 分开记录。回测指标基于 1,000 USDT 基准及单边 5bp 手续费、历史资金费率与 1m 双向悲观棘轮核验；实盘切换收益为已结束区间的账户权益差额。
    </p>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="load"
    />
    <p v-if="!catalog && !error">
      加载中…
    </p>
    <div class="grid items-start gap-4 lg:grid-cols-2">
      <details
        v-for="item in catalog?.items"
        :key="item.key"
        class="rounded-lg border bg-card p-4"
        :data-testid="`strategy-card-${item.key}`"
      >
        <summary class="cursor-pointer font-semibold">
          <span>{{ item.name }}</span>
          <span
            v-if="item.research"
            class="ml-2 rounded bg-muted px-2 py-0.5 text-xs font-normal text-muted-foreground"
          >
            年化 +{{ item.research.cagr_pct.toFixed(2) }}% · DD {{ item.research.max_dd_pct.toFixed(2) }}%
          </span>
          <span
            v-for="env in (['paper', 'live'] as const)"
            :key="env"
            class="text-xs text-muted-foreground"
          >
            {{ catalog?.selected[env] === item.key ? ' · ' + (env === 'paper' ? 'Paper' : 'Live') + ' 使用中' : '' }}
          </span>
          <dl class="mt-3 grid grid-cols-3 gap-2 text-sm font-normal">
            <div>
              <dt class="text-muted-foreground">
                回测收益 (1k 基准)
              </dt>
              <dd class="font-medium">
                {{ usdt(item.backtest) }}
              </dd>
            </div>
            <div>
              <dt class="text-muted-foreground">
                Paper Trade 收益
              </dt>
              <dd class="font-medium">
                {{ usdt(item.paper) }}
              </dd>
            </div>
            <div>
              <dt class="text-muted-foreground">
                Live Trade 收益
              </dt>
              <dd class="font-medium">
                {{ usdt(item.live) }}
              </dd>
            </div>
          </dl>
        </summary>
        <p class="my-3 text-sm">
          {{ item.description }} · {{ catalog?.interval_seconds }} 秒巡检
        </p>

        <p
          v-if="item.research"
          class="mb-2 text-xs text-muted-foreground"
        >
          研究范围：{{ item.research.scope }} · 信号窗口 {{ item.research.eval_minutes }} 分钟 ·
          Sharpe {{ item.research.sharpe.toFixed(2) }} · Calmar {{ item.research.calmar.toFixed(2) }}
        </p>

        <p
          v-if="item.parameters"
          class="text-sm text-muted-foreground"
        >
          <template v-if="item.parameters.portfolio">
            组合上限 {{ item.parameters.max_gross_leverage }}× · 最多 {{ item.parameters.top_k }} 槽 ·
            24h-ATR 棘轮 ({{ item.parameters.sl_r }}R 止损 / {{ item.parameters.t1_trig_r }}R→+{{ item.parameters.t1_lock_r }}R / {{ item.parameters.t2_trig_r }}R→追踪 {{ item.parameters.trail_r }}R) ·
          </template>
          Demo 名义额度 {{ item.parameters.notional }} USDT · 杠杆上限 {{ item.parameters.leverage_limit }}× ·
          止损上限 {{ item.parameters.stop_pct }}% · 最大亏损 {{ item.parameters.max_loss }} USDT
        </p>
        <h3 class="mt-4 font-medium">
          切换记录
        </h3>
        <p
          v-if="!item.periods.length"
          class="text-sm text-muted-foreground"
        >
          暂无使用记录
        </p>
        <ul class="divide-y">
          <li
            v-for="p in item.periods"
            :key="p.environment + p.start"
            class="py-2 text-sm"
          >
            {{ p.environment === 'paper' ? 'Paper Trade' : 'Live Trade' }} · {{ formatDateTime(p.start) }} 至 {{ p.end ? formatDateTime(p.end) : '使用中' }}
            <p>{{ usdt(p.start_equity) }} → {{ usdt(p.end_equity) }} · 收益 {{ usdt(p.profit) }}</p>
          </li>
        </ul>
      </details>
    </div>
  </main>
</template>
