<script setup lang="ts">
import StockIdentity from '@/components/stocks/StockIdentity.vue';
import { nextTick, ref, watch } from 'vue';
import { ArrowUpRight } from 'lucide-vue-next';
import type { ContractQuote } from '@/api/contracts';
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs';
import { Separator } from '@/components/ui/separator';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { useStockDetail } from '@/composables/useStockDetail';
import MinuteForecastSwitch from '@/components/stocks/detail/MinuteForecastSwitch.vue';
import OpportunityAlertSwitch from '@/components/stocks/detail/OpportunityAlertSwitch.vue';
import ChartPeriodSelector from '@/components/market-data/instrument-table/ChartPeriodSelector.vue';
import type { ChartPeriod } from '@/components/market-data/instrument-table/state';
import { signedTextClass } from '@/utils/marketTone';
import { anchorMarket } from './anchorMarket';
import ContractRowChart from './ContractRowChart.vue';
import ContractMarketMetrics from './ContractMarketMetrics.vue';
const tabs = [
  { value: 'market', label: '行情' }, { value: 'flow', label: '多空与资金' },
  { value: 'liquidity', label: '盘口' }, { value: 'settings', label: '预测与提醒' },
];

const props = defineProps<{ row: ContractQuote }>();
const emit = defineEmits<{ close: [] }>();
const detail = useStockDetail();
const period = ref<ChartPeriod>('1m');
const activeTab = ref('market');
watch(() => props.row.symbol, () => { activeTab.value = 'market'; period.value = '1m'; });
async function openAnchor() {
  const code = props.row.underlying_symbol;
  if (!code) return;
  emit('close');
  await nextTick();
  detail.open({ code, marketType: anchorMarket(code), name: null });
}
</script>
<template>
  <Dialog
    open
    @update:open="open => { if (!open) emit('close'); }"
  >
    <DialogContent class="flex h-[min(90dvh,54rem)] max-h-[calc(100dvh-2rem)] min-w-0 flex-col gap-0 overflow-hidden p-0 sm:p-0 sm:max-w-5xl">
      <DialogHeader class="shrink-0 p-4 pr-14 text-left sm:p-6 sm:pr-16">
        <DialogTitle class="flex flex-wrap items-center gap-2 text-xl">
          {{ row.symbol }}
          <span class="rounded-md border px-2 py-0.5 text-xs font-normal text-muted-foreground">USDT 永续</span>
        </DialogTitle>
        <DialogDescription>Binance · 合约行情与市场结构</DialogDescription>
        <div class="mt-3 flex flex-wrap items-center justify-between gap-3">
          <div class="flex flex-wrap items-baseline gap-2 tabular-nums">
            <strong class="text-3xl font-semibold tracking-tight">{{ row.quote?.price.toLocaleString('en-US', { maximumFractionDigits: 10 }) ?? '—' }}</strong>
            <span class="text-xs text-muted-foreground">USDT</span>
            <span
              v-if="row.quote"
              :class="signedTextClass(row.quote.change_pct)"
              class="rounded-md bg-muted/50 px-2 py-1 text-sm font-medium"
            >{{ row.quote.change_pct > 0 ? '+' : '' }}{{ row.quote.change_pct.toFixed(2) }}% <span class="text-xs text-muted-foreground">24h</span></span>
          </div>
          <Button
            v-if="row.underlying_symbol"
            variant="outline"
            size="sm"
            @click="openAnchor"
          >
            锚定标的 <StockIdentity
              v-if="/\.(US|SH|SZ|BJ|HK)$/i.test(row.underlying_symbol)"
              :code="row.underlying_symbol"
            /><template v-else>
              {{ row.underlying_symbol }}
            </template>
            <ArrowUpRight />
          </Button>
        </div>
      </DialogHeader>
      <Tabs
        v-model="activeTab"
        class="flex min-h-0 min-w-0 flex-1 flex-col gap-0"
      >
        <div class="shrink-0 overflow-x-auto px-4 pb-3 sm:px-6">
          <TabsList
            class="w-max min-w-full justify-start"
            data-testid="contract-detail-tabs"
          >
            <TabsTrigger
              v-for="tab in tabs"
              :key="tab.value"
              :value="tab.value"
              class="shrink-0"
            >
              {{ tab.label }}
            </TabsTrigger>
          </TabsList>
        </div>
        <Separator />
        <TabsContent
          :key="row.symbol + activeTab"
          :value="activeTab"
          class="m-0 min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-contain p-4 sm:p-6 [scrollbar-gutter:stable]"
        >
          <div
            v-if="activeTab === 'market'"
            class="space-y-3"
          >
            <ChartPeriodSelector v-model="period" />
            <ContractRowChart
              :row="row"
              :period="period"
              chart-only
            />
          </div>
          <ContractMarketMetrics
            v-else-if="activeTab === 'flow'"
            :row="row"
            section="flow"
          />
          <ContractMarketMetrics
            v-else-if="activeTab === 'liquidity'"
            :row="row"
            section="liquidity"
          />
          <div
            v-else
            class="space-y-4"
          >
            <section class="space-y-3 rounded-xl border bg-card p-4">
              <div>
                <h3 class="font-semibold">
                  Kronos 预测
                </h3>
                <p class="mt-1 text-xs text-muted-foreground">
                  开启后在 1min K 线显示预测蜡烛。
                </p>
              </div>
              <MinuteForecastSwitch
                :symbol="row.symbol"
                contract
              />
            </section>
            <section class="space-y-3 rounded-xl border bg-card p-4">
              <div>
                <h3 class="font-semibold">
                  短线机会
                </h3>
                <p class="mt-1 text-xs text-muted-foreground">
                  按现有跟踪规则推送提醒。
                </p>
              </div>
              <OpportunityAlertSwitch
                :symbol="row.symbol"
                contract
              />
            </section>
          </div>
        </TabsContent>
      </Tabs>
    </DialogContent>
  </Dialog>
</template>
