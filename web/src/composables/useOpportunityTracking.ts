import { onScopeDispose, shallowRef } from 'vue';
import { fetchOpportunityTracking, type OpportunityTracking } from '@/api/opportunityAlert';
import { useVisiblePolling } from './useVisiblePolling';

export function useOpportunityTracking() {
  const states = shallowRef<Record<string, OpportunityTracking>>({});
  const unavailable = shallowRef(false);
  const controller = new AbortController();
  let busy = false;
  async function refresh() {
    if (busy) return;
    busy = true;
    try {
      states.value = await fetchOpportunityTracking(controller.signal) ?? {};
      unavailable.value = false;
    } catch {
      if (!controller.signal.aborted) unavailable.value = true;
    } finally { busy = false; }
  }
  void refresh();
  useVisiblePolling(refresh, 10_000);
  onScopeDispose(() => controller.abort());
  return { states, unavailable };
}
