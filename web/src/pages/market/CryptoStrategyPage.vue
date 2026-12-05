<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue';
import { loadBacktests, type HistoricalStrategy } from '@/api/cryptoStrategy';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { ArrowUpRight } from 'lucide-vue-next';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@/components/ui/dialog';
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs';
import { Separator } from '@/components/ui/separator';
import StrategyResearchPanel from '@/components/crypto-strategy/StrategyResearchPanel.vue';
import StrategyPerformanceRow from '@/components/crypto-strategy/StrategyPerformanceRow.vue';
import StrategyMetadataSummary from '@/components/strategies/StrategyMetadataSummary.vue';
import StrategyRulesPanel from '@/components/strategies/StrategyRulesPanel.vue';
import { signedValue, performanceTone } from '@/utils/cryptoSimulation';

const selected = ref<HistoricalStrategy | null>(null);
const tab = ref('performance');
function openDetail(item: HistoricalStrategy) { selected.value = item; tab.value = 'performance'; }
const presets = ref<HistoricalStrategy[]>([]);
const error = ref<ParsedApiError | null>(null);
const loading = ref(true);
const controller = new AbortController();
const rows = computed(() => presets.value.map(item => {
  const research = item.research;
  const metrics = research || item.backtest != null ? [
    { label: '年化收益率', value: research ? signedValue(research.cagr_pct) + '%' : '—', color: performanceTone(research?.cagr_pct ?? null) },
    { label: '最大回撤', value: research ? research.max_dd_pct.toFixed(2) + '%' : '—' },
    { label: '回测净收益', hint: '按 1,000 USDT 初始权益回测', value: signedValue(item.backtest), unit: item.backtest == null ? '' : 'USDT' },
    { label: '夏普比率', value: research?.sharpe.toFixed(2) ?? '—' },
    { label: 'Calmar 比率', value: research?.calmar.toFixed(2) ?? '—' },
  ] : [];
  return { item, metrics };
}));
async function load() {
  loading.value = true;
  try { presets.value = (await loadBacktests(controller.signal)).items; error.value = null; }
  catch (err) { if (!controller.signal.aborted) error.value = getParsedApiError(err); }
  finally { loading.value = false; }
}
onMounted(load);
onBeforeUnmount(() => controller.abort());
</script>

<template>
  <main class="space-y-5 py-6">
    <header class="flex flex-wrap items-end justify-between gap-3 border-b pb-5">
      <div>
        <h1 class="text-3xl font-semibold tracking-tight">
          Strategy
        </h1>
        <p class="mt-2 text-sm text-muted-foreground">
          合约策略 · 历史回测表现
        </p>
      </div>
      <p
        v-if="presets.length"
        class="text-xs text-muted-foreground"
      >
        {{ presets.length }} 套策略
      </p>
    </header>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重试"
      @action="load"
    />
    <p v-if="loading">
      正在读取历史回测…
    </p>
    <div class="flex min-w-0 flex-col gap-3">
      <StrategyPerformanceRow
        v-for="{ item, metrics } in rows"
        :key="item.key"
        :metrics="metrics"
        :data-testid="`strategy-card-${item.key}`"
      >
        <template #identity>
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="text-lg font-semibold tracking-tight">
              {{ item.name }}
            </h2>
            <span class="rounded border bg-muted/40 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">{{ item.key }}</span>
          </div>
          <p
            v-if="item.research || item.metadata"
            class="text-xs text-muted-foreground"
          >
            {{ item.research ? `${item.research.scope} · ${item.research.eval_minutes}m 窗口` : item.metadata?.universe }}
          </p>
        </template>
        <template #empty>
          <p class="text-sm text-muted-foreground">
            暂无回测数据
          </p>
        </template>
        <div class="flex justify-end border-t px-4 py-2 sm:px-5">
          <Button
            variant="ghost"
            size="sm"
            @click="openDetail(item)"
          >
            查看策略详情 <ArrowUpRight class="size-4" />
          </Button>
        </div>
      </StrategyPerformanceRow>
    </div>
    <Dialog
      :open="!!selected"
      @update:open="open => { if (!open) selected = null; }"
    >
      <DialogContent class="flex h-[min(90dvh,48rem)] max-h-[calc(100dvh-2rem)] min-w-0 flex-col gap-0 overflow-hidden p-0 sm:p-0 sm:max-w-5xl">
        <template v-if="selected">
          <DialogHeader class="shrink-0 p-4 pr-14 text-left sm:p-6 sm:pr-16">
            <DialogTitle class="text-xl">
              {{ selected.name }}
            </DialogTitle>
            <DialogDescription>合约策略 · 历史回测与规则说明</DialogDescription>
            <StrategyMetadataSummary
              :strategy-key="selected.key"
              :metadata="selected.metadata"
              :fallback-description="selected.description"
            />
          </DialogHeader>
          <Tabs
            v-model="tab"
            class="flex min-h-0 min-w-0 flex-1 flex-col gap-0"
          >
            <div class="shrink-0 overflow-x-auto px-4 pb-3 sm:px-6">
              <TabsList
                class="w-max min-w-full justify-start"
                data-testid="historical-strategy-tabs"
              >
                <TabsTrigger value="performance">
                  回测表现
                </TabsTrigger>
                <TabsTrigger value="rules">
                  策略规则
                </TabsTrigger>
              </TabsList>
            </div>
            <Separator />
            <TabsContent
              :key="tab"
              :value="tab"
              class="m-0 min-h-0 min-w-0 flex-1 overflow-y-auto p-4 sm:p-6"
            >
              <StrategyResearchPanel
                v-if="tab === 'performance'"
                :research="selected.research"
                :backtest="selected.backtest"
              />
              <StrategyRulesPanel
                v-else
                :strategy-key="selected.key"
                :metadata="selected.metadata"
                :rules="selected.rules"
                :fallback-description="selected.description"
              />
            </TabsContent>
          </Tabs>
        </template>
      </DialogContent>
    </Dialog>
  </main>
</template>
