import { computed, onScopeDispose, ref, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { ratios } from '@/api/styleRatios';
import type { Market } from '@/types/styleRatios';
import { windows, type HistoryWindow, type Rotation } from '@/types/styleRotation';

export function useStyleRotation(props: { market: Market; date: string; revision: number }) {
  const route = useRoute(),
    router = useRouter();
  const data = shallowRef<Rotation>(),
    error = ref<ParsedApiError>();
  const period = computed(() =>
    Object.hasOwn(windows, String(route.query.window)) ? (route.query.window as HistoryWindow) : '1y',
  );
  const tail = computed(() => ([5, 10, 20].includes(Number(route.query.tail)) ? Number(route.query.tail) : 10));
  const focus = computed(() => data.value?.assets.find((a) => a.leg.code === route.query.focus));
  const active = computed(() => data.value?.components.find((c) => c.pairKey === route.query.component)?.pairKey);
  const breakdown = computed(() => route.query.panel === 'score');
  const index = ref(0),
    playing = ref(false),
    resetDay = ref(false);
  const day = computed(() => data.value?.sessions[index.value]);
  let timer: ReturnType<typeof setInterval> | undefined;
  function stop() {
    clearInterval(timer);
    playing.value = false;
  }
  function replace(patch: Record<string, string | undefined>) {
    return router.replace({ query: { ...route.query, market: props.market, ...patch } });
  }
  function inspect(patch: Record<string, string | undefined>) {
    // Keep the selected driver, ETF or new window on the frame the user clicked.
    if (!playing.value) return replace(patch);
    stop();
    return replace({ ...patch, play_day: day.value });
  }
  function restore() {
    stop();
    const d = data.value;
    if (!d) return;
    const i = d.sessions.indexOf(String(route.query.play_day));
    resetDay.value = !!route.query.play_day && i < d.meta.offset;
    index.value = i >= d.meta.offset ? i : d.sessions.length - 1;
  }
  watch(() => route.query.play_day, restore);
  watch(
    [() => props.market, () => props.date, () => props.revision, period],
    async ([market, date, , window], _, clean) => {
      stop();
      const ctrl = new AbortController();
      clean(() => ctrl.abort());
      data.value = error.value = undefined;
      try {
        const result = await ratios.rotation(market, date, window, ctrl.signal);
        if (ctrl.signal.aborted) return;
        data.value = result;
        restore();
      } catch (e) {
        if (!ctrl.signal.aborted) error.value = getParsedApiError(e);
      }
    },
    { immediate: true },
  );
  function lock(i: number) {
    stop();
    const d = data.value;
    if (!d) return;
    index.value = Math.max(d.meta.offset, Math.min(i, d.sessions.length - 1));
    resetDay.value = false;
    return replace({ play_day: day.value });
  }
  function toggle() {
    const d = data.value;
    if (!d) return;
    if (playing.value) return lock(index.value);
    if (index.value === d.sessions.length - 1) index.value = d.meta.offset;
    playing.value = true;
    resetDay.value = false;
    timer = setInterval(
      () => {
        if (++index.value >= d.sessions.length - 1) void lock(d.sessions.length - 1);
      },
      globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 1600 : 800,
    );
  }
  function latest() {
    stop();
    if (data.value) index.value = data.value.sessions.length - 1;
    return replace({ play_day: undefined, as_of: undefined });
  }
  async function openPair(pair: string, fromTable = false) {
    const selected = day.value;
    if (!selected) return;
    stop();
    const component = fromTable ? pair : undefined;
    if (route.query.play_day !== selected || route.query.component !== component) {
      if (await replace({ play_day: selected, component })) return;
    }
    await router.push({
      query: {
        ...route.query,
        view: undefined,
        pair,
        rule: undefined,
        start: undefined,
        as_of: selected,
        play_day: undefined,
        focus: undefined,
        tail: undefined,
        panel: undefined,
        component: undefined,
        window: undefined,
      },
    });
  }
  onScopeDispose(stop);
  return {
    data,
    error,
    period,
    tail,
    focus,
    active,
    breakdown,
    index,
    day,
    playing,
    resetDay,
    lock,
    toggle,
    latest,
    replace,
    inspect,
    openPair,
  };
}
