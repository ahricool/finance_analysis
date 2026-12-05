<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { contractsApi, type ContractQuote, type Depth } from '@/api/contracts';
import { useCurrentTime } from '@/composables/useCurrentTime';
import { formatFullDateTimeWithTimezone as time } from '@/utils/format';
import { queueTableRequest } from '@/utils/tableRequests';
import { signedTextClass } from '@/utils/marketTone';
import ContractMetricHistory from './ContractMetricHistory.vue';

const props = withDefaults(defineProps<{ row: ContractQuote; section?: 'all' | 'flow' | 'liquidity'; fallbackPrice?: number }>(), { section: 'all', fallbackPrice: undefined });
const flow = computed(() => props.section !== 'liquidity');
const liquidity = computed(() => props.section !== 'flow');
const now = useCurrentTime(5_000);
const depth = ref<Depth | null>(null);
watch([() => props.row.symbol, liquidity], ([symbol, enabled], _, cleanup) => {
  depth.value = null;
  if (!enabled) return;
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout>;
  async function refresh() {
    try {
      const snapshot = await queueTableRequest(controller.signal, () => contractsApi.depth(symbol, controller.signal));
      if (!controller.signal.aborted) depth.value = snapshot;
    } catch { if (!controller.signal.aborted) depth.value = null; }
    if (!controller.signal.aborted) timer = setTimeout(refresh, 5000);
  }
  cleanup(() => { controller.abort(); clearTimeout(timer); });
  void refresh();
}, { immediate: true });
const freshDepth = computed(() => depth.value && Math.abs(now.value.getTime() - depth.value.timestamp) < 15000 ? depth.value : null);
const ratioKinds = [
  { key: 'accounts', label: '全市场账户' }, { key: 'top_accounts', label: '大户账户' }, { key: 'top_positions', label: '大户仓位规模' },
] as const;
const precision = computed(() => {
  const price = props.row.quote?.price ?? props.fallbackPrice ?? props.row.mark?.mark_price ?? props.row.book?.bid ?? 1;
  return price >= 100 ? 2 : price > 0 ? Math.max(2, Math.min(10, 3 - Math.floor(Math.log10(price)))) : 2;
});
const amount = (v?: number | null, digits = 2) => v == null || !Number.isFinite(v) ? '—' : v.toLocaleString('en-US', { maximumFractionDigits: digits });
const price = (v?: number | null) => amount(v, precision.value);
const share = (v?: number | null) => v == null ? '—' : (v * 100).toFixed(2) + '%';
const ratio = (v?: number | null) => v == null ? '—' : v.toFixed(2) + ' 倍';
const percent = (v?: number | null) => v == null ? '—' : (v > 0 ? '+' : '') + v.toFixed(2) + '%';
const buyShare = computed(() => {
  const taker = props.row.metrics?.taker;
  return taker && taker.buy + taker.sell > 0 ? taker.buy / (taker.buy + taker.sell) : null;
});
const depthShare = computed(() => {
  const d = freshDepth.value;
  return d?.bids != null && d.asks != null && d.bids + d.asks > 0 ? d.bids / (d.bids + d.asks) : null;
});
const marketRatios = computed(() => ratioKinds.map(kind => ({ ...kind, data: props.row.metrics?.[kind.key],
  status: props.row.metrics?.status[kind.key] })));
</script>

<template>
  <div
    class="min-w-0 space-y-4"
    :class="section === 'all' ? 'border-t pt-3' : ''"
  >
    <div
      v-if="section === 'all'"
      class="grid gap-4 text-sm sm:grid-cols-2 xl:grid-cols-3"
    >
      <section>
        <h3 class="font-semibold">
          多空结构
        </h3>
        <p class="text-xs text-muted-foreground">
          5 分钟截面 · {{ time(row.metrics?.timestamp) }}
        </p>
        <dl
          v-for="kind in ratioKinds"
          :key="kind.key"
          class="mt-2"
        >
          <dt>{{ kind.label }}多空比</dt>
          <dd>{{ ratio(row.metrics?.[kind.key]?.ratio) }} · 多 {{ share(row.metrics?.[kind.key]?.long) }} / 空 {{ share(row.metrics?.[kind.key]?.short) }}</dd>
          <dd
            v-if="row.metrics?.status[kind.key] === 'unauthorized'"
            class="text-xs text-muted-foreground"
          >
            缺少行情权限
          </dd>
        </dl>
      </section>
      <section>
        <h3 class="font-semibold">
          持仓量与主动成交
        </h3>
        <dl class="mt-2 space-y-1">
          <dt>OI 数量 / 名义价值</dt>
          <dd>{{ amount(row.metrics?.oi?.quantity) }} / {{ amount(row.metrics?.oi?.usdt) }} USDT</dd>
          <dt>5m 主动买量 / 卖量（标的数量）</dt>
          <dd>{{ amount(row.metrics?.taker?.buy) }} / {{ amount(row.metrics?.taker?.sell) }} · {{ ratio(row.metrics?.taker?.ratio) }}</dd>
          <dt>标记价 / 指数价 · 偏离率</dt>
          <dd>{{ price(row.mark?.mark_price) }} / {{ price(row.mark?.index_price) }} · {{ percent(row.mark?.basis == null ? null : row.mark.basis * 100) }}</dd>
          <dt>标记行情 / 下次资金结算</dt><dd>{{ time(row.mark?.timestamp) }} / {{ time(row.mark?.next_funding) }}</dd>
        </dl>
      </section>
      <section>
        <h3 class="font-semibold">
          盘口流动性
        </h3>
        <dl class="mt-2 space-y-1">
          <dt>最优买 / 卖 · 价差</dt>
          <dd>{{ price(row.book?.bid) }} / {{ price(row.book?.ask) }} · {{ amount(row.book?.spread_bps) }} bps</dd>
          <dd class="text-xs text-muted-foreground">
            {{ time(row.book?.timestamp) }}
          </dd>
          <dt>前 10 档名义额（USDT）</dt>
          <dd>买 {{ amount(freshDepth?.bids) }}（{{ freshDepth?.bids_levels ?? '—' }} 档） / 卖 {{ amount(freshDepth?.asks) }}（{{ freshDepth?.asks_levels ?? '—' }} 档）</dd>
          <dd class="text-xs text-muted-foreground">
            {{ time(freshDepth?.timestamp) }}
          </dd>
        </dl>
      </section>
    </div>
    <template v-else-if="flow">
      <section class="space-y-3">
        <div class="flex flex-wrap items-baseline justify-between gap-2">
          <h3 class="font-semibold">
            多空结构
          </h3>
          <span class="text-xs text-muted-foreground">5 分钟截面 · {{ time(row.metrics?.timestamp) }}</span>
        </div>
        <div class="grid grid-cols-2 gap-3 sm:grid-cols-3">
          <div
            v-for="(kind, index) in marketRatios"
            :key="kind.key"
            :class="index === 0 ? 'col-span-2 sm:col-span-1' : ''"
            class="min-w-0 rounded-xl border bg-card p-4"
          >
            <p class="text-xs text-muted-foreground">
              {{ kind.label }}多空比
            </p>
            <p class="mt-2 text-2xl font-semibold tabular-nums">
              {{ ratio(kind.data?.ratio) }}
            </p>
            <div
              v-if="kind.data"
              class="my-3 flex h-2 overflow-hidden rounded-full bg-muted"
              aria-hidden="true"
            >
              <span
                class="bg-market-up"
                :style="{ width: share(kind.data.long) }"
              />
              <span
                class="bg-market-down"
                :style="{ width: share(kind.data.short) }"
              />
            </div>
            <div class="mt-2 flex flex-wrap justify-between gap-1 text-xs tabular-nums">
              <span class="text-market-up">多 {{ share(kind.data?.long) }}</span>
              <span class="text-market-down">空 {{ share(kind.data?.short) }}</span>
            </div>
            <p
              v-if="kind.status === 'unauthorized'"
              class="mt-2 text-xs text-muted-foreground"
            >
              缺少行情权限
            </p>
          </div>
        </div>
      </section>
      <section class="space-y-3">
        <h3 class="font-semibold">
          持仓量与主动成交
        </h3>
        <div class="grid gap-3 sm:grid-cols-2">
          <div class="min-w-0 rounded-xl border bg-card p-4">
            <p class="text-xs text-muted-foreground">
              OI 数量
            </p>
            <p class="mt-2 text-xl font-semibold tabular-nums">
              {{ amount(row.metrics?.oi?.quantity) }}
            </p>
            <dl class="mt-3 grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-2 text-xs">
              <dt class="text-muted-foreground">
                名义价值（USDT）
              </dt>
              <dd class="break-words text-right tabular-nums">
                {{ amount(row.metrics?.oi?.usdt) }}
              </dd>
              <dt class="text-muted-foreground">
                1h OI 变化
              </dt>
              <dd
                :class="signedTextClass(row.metrics?.oi_change)"
                class="break-words text-right tabular-nums"
              >
                {{ percent(row.metrics?.oi_change == null ? null : row.metrics.oi_change * 100) }}
              </dd>
            </dl>
          </div>
          <div class="min-w-0 rounded-xl border bg-card p-4">
            <p class="text-xs text-muted-foreground">
              5m 主动买入占比
            </p>
            <p class="mt-2 text-xl font-semibold tabular-nums">
              {{ share(buyShare) }}
            </p>
            <div
              v-if="buyShare != null"
              class="my-3 flex h-2 overflow-hidden rounded-full bg-muted"
              aria-hidden="true"
            >
              <span
                class="bg-market-up"
                :style="{ width: share(buyShare) }"
              />
              <span
                class="bg-market-down"
                :style="{ width: share(1 - buyShare) }"
              />
            </div>
            <dl class="mt-3 grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-2 text-xs">
              <dt class="text-muted-foreground">
                主动买 / 卖量（标的数量）
              </dt>
              <dd class="break-words text-right tabular-nums">
                {{ amount(row.metrics?.taker?.buy) }} / {{ amount(row.metrics?.taker?.sell) }}
              </dd>
              <dt class="text-muted-foreground">
                主动买卖比
              </dt>
              <dd class="break-words text-right tabular-nums">
                {{ ratio(row.metrics?.taker?.ratio) }}
              </dd>
            </dl>
          </div>
        </div>
      </section>
    </template>
    <section
      v-if="section === 'liquidity'"
      class="space-y-3"
    >
      <h3 class="font-semibold">
        盘口流动性
      </h3>
      <div class="grid gap-3 md:grid-cols-2">
        <div class="min-w-0 rounded-xl border bg-card p-4">
          <div class="flex items-center justify-between gap-2">
            <p class="text-xs text-muted-foreground">
              最优买 / 卖 · 价差
            </p>
            <span class="rounded-md bg-muted px-2 py-1 text-xs tabular-nums">{{ amount(row.book?.spread_bps) }} bps</span>
          </div>
          <div class="mt-3 grid grid-cols-2 gap-3 text-lg font-semibold tabular-nums">
            <div class="text-market-up">
              <p class="text-xs font-normal text-muted-foreground">
                买一
              </p>{{ price(row.book?.bid) }}
            </div>
            <div class="text-right text-market-down">
              <p class="text-xs font-normal text-muted-foreground">
                卖一
              </p>{{ price(row.book?.ask) }}
            </div>
          </div>
          <p class="mt-2 text-xs text-muted-foreground">
            {{ time(row.book?.timestamp) }}
          </p>
          <div class="mt-4 border-t pt-3">
            <p class="text-xs text-muted-foreground">
              前 10 档名义额（USDT）
            </p>
            <div
              v-if="depthShare != null"
              class="my-3 flex h-2 overflow-hidden rounded-full bg-muted"
              aria-hidden="true"
            >
              <span
                class="bg-market-up"
                :style="{ width: share(depthShare) }"
              />
              <span
                class="bg-market-down"
                :style="{ width: share(1 - depthShare) }"
              />
            </div>
            <p class="mt-2 flex flex-wrap justify-between gap-2 text-xs tabular-nums">
              <span>买 {{ amount(freshDepth?.bids) }}（{{ freshDepth?.bids_levels ?? '—' }} 档）</span>
              <span>卖 {{ amount(freshDepth?.asks) }}（{{ freshDepth?.asks_levels ?? '—' }} 档）</span>
            </p>
            <p class="mt-2 text-xs text-muted-foreground">
              {{ time(freshDepth?.timestamp) }}
            </p>
          </div>
        </div>
        <div class="min-w-0 rounded-xl border bg-card p-4">
          <p class="text-xs text-muted-foreground">
            标记价 / 指数价
          </p>
          <dl class="mt-3 grid grid-cols-[1fr_auto] gap-3 text-sm tabular-nums">
            <dt class="text-muted-foreground">
              标记价
            </dt><dd>{{ price(row.mark?.mark_price) }}</dd>
            <dt class="text-muted-foreground">
              指数价
            </dt><dd>{{ price(row.mark?.index_price) }}</dd>
            <dt class="text-muted-foreground">
              偏离率
            </dt><dd :class="signedTextClass(row.mark?.basis)">
              {{ percent(row.mark?.basis == null ? null : row.mark.basis * 100) }}
            </dd>
          </dl>
          <dl class="mt-4 space-y-2 border-t pt-3 text-xs">
            <dt class="text-muted-foreground">
              标记行情
            </dt><dd>{{ time(row.mark?.timestamp) }}</dd>
            <dt class="text-muted-foreground">
              下次资金结算
            </dt><dd>{{ time(row.mark?.next_funding) }}</dd>
          </dl>
        </div>
      </div>
    </section>
    <ContractMetricHistory
      v-if="flow"
      :symbol="row.symbol"
      :boundary="row.metrics?.timestamp"
      :initial-metric="section === 'flow' ? 'accounts' : ''"
    />
  </div>
</template>
