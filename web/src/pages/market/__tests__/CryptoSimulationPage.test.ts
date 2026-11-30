import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import { loadSimulation } from '@/api/cryptoStrategy';
import CryptoSimulationPage from '../CryptoSimulationPage.vue';

vi.mock('@/api/cryptoStrategy', async (original) => ({
  ...await original<typeof import('@/api/cryptoStrategy')>(), loadSimulation: vi.fn(),
}));

it('displays both accounts, polls and releases the request on navigation', async () => {
  vi.useFakeTimers();
  const item = {
    strategy: 'ema_cross', name: 'EMA Cross', status: 'WAITING_QUOTE', symbol: 'ETHUSDT',
    started: 1000, evaluated: 1000, quote_time: null, price: null, realized: 0, unrealized: 0,
    equity: 1000, trades: [],
  };
  vi.mocked(loadSimulation).mockResolvedValue({
    initial_equity: 1000, items: [item, { ...item, strategy: 'perpetual_drive', name: 'Perpetual Drive' }],
  });
  const wrapper = mount(CryptoSimulationPage);
  try {
    await flushPromises();
    expect(wrapper.findAll('article')).toHaveLength(2);
    expect(wrapper.text()).toContain('等待新报价');
    expect(wrapper.text()).toContain('0.00%');
    await vi.advanceTimersByTimeAsync(5000);
    expect(loadSimulation).toHaveBeenCalledTimes(2);
  } finally {
    wrapper.unmount();
    vi.useRealTimers();
  }
  expect(vi.mocked(loadSimulation).mock.calls[0][0].aborted).toBe(true);
});
