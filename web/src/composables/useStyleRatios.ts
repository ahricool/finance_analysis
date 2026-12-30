import { computed, ref, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useMarket } from './useMarket';
import { ratios } from '@/api/styleRatios';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import type { Card, Detail, Performance } from '@/types/styleRatios';

export function useStyleRatios() {
  const { market } = useMarket(),
    route = useRoute(),
    router = useRouter();
  const cards = shallowRef<Card[]>([]),
    detail = shallowRef<Detail>(),
    performance = shallowRef<Performance>();
  const error = ref<ParsedApiError>(),
    revision = ref(0),
    loading = ref(false),
    compare = ref(false);
  const query = (k: string) => (typeof route.query[k] === 'string' ? String(route.query[k]) : '');
  const rotation = computed(() => query('view') === 'rotation');
  const date = computed(() => query('as_of')),
    start = computed(() => query('start'));
  const range = computed(() => (['1y', '3y', '5y', '10y', 'all'].includes(query('range')) ? query('range') : '5y'));
  const selected = computed(() => cards.value.find((c) => c.key === query('pair')) || cards.value[0]);
  const rule = computed(() =>
    selected.value?.config.rules.includes(query('rule')) ? query('rule') : selected.value?.rule || '',
  );
  function set(values: Record<string, string | undefined>) {
    return router.push({ query: { ...route.query, market: market.value, ...values } });
  }
  function choose(pair: string) {
    return set({ pair, rule: undefined, start: undefined });
  }
  function fail(e: unknown) {
    error.value = getParsedApiError(e);
  }
  function refresh() {
    revision.value++;
  }
  watch(
    [market, date, revision, rotation],
    async ([m, d], _, clean) => {
      const ctrl = new AbortController();
      clean(() => ctrl.abort());
      cards.value = [];
      error.value = undefined;
      loading.value = !rotation.value;
      if (rotation.value) return;
      try {
        const data = await ratios.overview(m, d, ctrl.signal);
        if (ctrl.signal.aborted) return;
        cards.value = data.items;
        if (
          (query('pair') && query('pair') !== selected.value?.key) ||
          (query('rule') && query('rule') !== rule.value)
        ) {
          await router.replace({ query: { ...route.query, pair: selected.value?.key, rule: undefined } });
        }
      } catch (e) {
        if (!ctrl.signal.aborted) fail(e);
      } finally {
        if (!ctrl.signal.aborted) loading.value = false;
      }
    },
    { immediate: true },
  );
  watch([selected, rule, date, rotation], async ([pair, r, d], _, clean) => {
    detail.value = undefined;
    if (rotation.value || !pair) return;
    error.value = undefined;
    const ctrl = new AbortController();
    clean(() => ctrl.abort());
    try {
      const result = await ratios.detail(pair.key, r, d, ctrl.signal);
      if (!ctrl.signal.aborted) detail.value = result;
    } catch (e) {
      if (!ctrl.signal.aborted) fail(e);
    }
  });
  watch([compare, detail, start, date, rotation], async ([active, item, s, d], _, clean) => {
    performance.value = undefined;
    if (rotation.value || !active || !item) return;
    const ctrl = new AbortController();
    clean(() => ctrl.abort());
    try {
      const data = await ratios.performance(item.key, d, s, ctrl.signal);
      if (ctrl.signal.aborted) return;
      if (data.version !== item.version) throw new Error('行情版本已变化，请刷新');
      performance.value = data;
    } catch (e) {
      if (!ctrl.signal.aborted) fail(e);
    }
  });
  return {
    market,
    rotation,
    revision,
    cards,
    selected,
    detail,
    performance,
    error,
    refresh,
    loading,
    compare,
    fail,
    range,
    date,
    start,
    rule,
    set,
    choose,
  };
}
