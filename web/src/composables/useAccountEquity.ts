import { computed, ref, shallowRef, watch } from 'vue';
import {
  fetchAccountEquity, type EquityHistory, type EquityPoint, type EquityRange,
} from '@/api/accountEquity';
import type { Environment } from '@/api/cryptoStrategy';
import { getParsedApiError, type ParsedApiError } from '@/api/error';

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
export const equityPresets = [
  { label: '1小时', duration: HOUR },
  { label: '6小时', duration: 6 * HOUR },
  { label: '24小时', duration: DAY },
  { label: '7天', duration: 7 * DAY },
  { label: '30天', duration: 30 * DAY },
  { label: '90天', duration: 90 * DAY },
  { label: '1年', duration: 365 * DAY },
  { label: '全部', duration: Infinity },
];

export function useAccountEquity(props: { environment: Environment; points: EquityPoint[] }) {
  const range = ref<number | Required<EquityRange>>(DAY);
  const history = shallowRef<EquityHistory & { pollAtRead?: EquityPoint }>();
  const error = shallowRef<ParsedApiError>();
  const loading = ref(false);
  const retry = ref(0);
  const local = computed(() => typeof range.value === 'number' && range.value <= DAY);
  const newest = computed(() => props.points.at(-1));

  // Reuse the account poll for short windows. Refresh long windows on new snapshots only.
  watch([
    range, () => props.environment, retry,
    () => !local.value && typeof range.value === 'number' ? newest.value?.time : undefined,
  ], async ([selection, environment], previous, onCleanup) => {
    if (previous[0] !== selection || previous[1] !== environment) history.value = undefined;
    error.value = undefined;
    loading.value = !local.value;
    if (local.value) return;
    const controller = new AbortController();
    onCleanup(() => controller.abort());
    const params = typeof selection === 'number'
      ? { start: Number.isFinite(selection) ? new Date(Date.now() - selection).toISOString() : undefined }
      : selection;
    try {
      const result = await fetchAccountEquity(environment, params, controller.signal);
      if (!controller.signal.aborted) history.value = { ...result, pollAtRead: newest.value };
    } catch (cause) {
      if (!controller.signal.aborted) error.value = getParsedApiError(cause);
    } finally {
      if (!controller.signal.aborted) loading.value = false;
    }
  });

  const points = computed(() => {
    const selection = range.value;
    const data = local.value ? props.points : history.value?.points ?? [];
    if (typeof selection !== 'number') return data;

    // An earlier poll may contain an older revision of the same timestamp.
    // Only overlay a subsequent poll, and keep the window rolling even during a sync outage.
    const last = newest.value;
    const now = Date.now();
    const visible = data.filter(point => {
      const time = Date.parse(point.time);
      return time >= now - selection && time <= now;
    });
    const tail = visible.at(-1);
    if (!local.value && last && last !== history.value?.pollAtRead && tail && Date.parse(tail.time) === Date.parse(last.time)) {
      visible[visible.length - 1] = last;
    }
    return visible;
  });
  const reduced = computed(() => !!history.value && history.value.total > history.value.points.length);
  return { range, points, reduced, loading, error, retry };
}
