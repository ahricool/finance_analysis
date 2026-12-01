import { onMounted, onUnmounted, ref } from 'vue';
import { loadSimulation, type Simulation } from '@/api/cryptoStrategy';
import { getParsedApiError, type ParsedApiError } from '@/api/error';

export function useCryptoSimulation() {
  const snapshot = ref<Simulation>();
  const error = ref<ParsedApiError | null>(null);
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout>;
  let loading = false;
  async function refresh() {
    if (loading || controller.signal.aborted) return;
    loading = true;
    clearTimeout(timer);
    try {
      const value = await loadSimulation(controller.signal);
      if (controller.signal.aborted) return;
      snapshot.value = value;
      error.value = null;
    } catch (e) {
      if (!controller.signal.aborted) error.value = getParsedApiError(e);
    } finally {
      loading = false;
      if (!controller.signal.aborted) timer = setTimeout(refresh, 5000);
    }
  }
  onMounted(refresh);
  onUnmounted(() => { clearTimeout(timer); controller.abort(); });
  return { snapshot, error, refresh };
}
