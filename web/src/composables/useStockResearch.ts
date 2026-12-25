import { computed, onBeforeUnmount, ref, shallowRef, type Ref } from 'vue';
import { performanceApi, type Strategy } from '@/api/performance';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import type { Market } from '@/api/stockStrategies';
import { researchMetrics } from '@/components/performance/display';
import type { Metric } from '@/components/strategies/StrategyPerformanceRow.vue';

const primary = new Map([
  ['cagr_pct', '回测年化'], ['maxdd_pct', '回测最大回撤'], ['sharpe', '回测 Sharpe'], ['calmar', '回测 Calmar'],
]);

function researchEntry(strategy: Strategy) {
  // Full NAV research already uses percentage points, unlike the settlement ratios.
  const metrics = researchMetrics(strategy).map(({ key, title, value }) => {
    const raw = strategy.research?.[key];
    const metric: Metric = { label: primary.get(key) ?? title, value };
    if (key.includes('maxdd')) metric.color = 'text-amber-700 dark:text-amber-400';
    if (key.endsWith('cagr_pct') && raw) metric.color = raw > 0 ? 'text-market-up' : 'text-market-down';
    return { key, ...metric };
  });
  return { strategy, metrics, summary: metrics.filter(m => primary.has(m.key)) };
}

// The catalog covers both markets. Fetch once, independently of account refreshes and pagination.
export function useStockResearch(market: Ref<Market>) {
  const catalog = shallowRef<Strategy[]>();
  const error = shallowRef<ParsedApiError>();
  const pending = ref(false);
  const controller = new AbortController();
  async function load() {
    if (pending.value || catalog.value) return;
    pending.value = true;
    error.value = undefined;
    try {
      const rows = await performanceApi.catalog(controller.signal);
      if (!controller.signal.aborted) catalog.value = rows;
    } catch (cause) {
      if (!controller.signal.aborted) error.value = getParsedApiError(cause);
    } finally {
      pending.value = false;
    }
  }
  void load();
  onBeforeUnmount(() => controller.abort());

  const entries = computed(() => new Map(catalog.value
    ?.filter(s => s.market === market.value)
    .map(s => [s.key, researchEntry(s)])));
  return { entries, error, pending, retry: load, unavailable: computed(() => !catalog.value && !pending.value) };
}
