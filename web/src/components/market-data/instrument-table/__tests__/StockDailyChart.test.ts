import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import { marketDataApi } from '@/api/marketData';
import MarketKLineChart from '../../MarketKLineChart.vue';
import StockDailyChart from '../StockDailyChart.vue';

vi.mock('@/api/marketData', () => ({ marketDataApi: { dailyBars: vi.fn() } }));
it('switches day, week, month and year using one bounded daily request', async () => {
  const row = { open: 1, high: 3, low: 1, close: 2, volume: 10, amount: 20 };
  vi.mocked(marketDataApi.dailyBars).mockResolvedValue({
    symbol: 'AAPL.US', market: 'US', interval: '1d', adjustment: 'forward', source: 'database',
    items: ['2025-12-31', '2026-01-05', '2026-01-06'].map(tradeDate => ({ ...row, tradeDate })),
  });
  const wrapper = mount(StockDailyChart, { props: { symbol: 'AAPL.US' }, global: { stubs: { MarketKLineChart: true } } });
  await flushPromises();
  const chart = () => wrapper.getComponent(MarketKLineChart);
  expect(chart().props('bars')).toHaveLength(3);
  for (const period of ['1w', '1M', '1y'] as const) {
    await wrapper.setProps({ period });
    expect(chart().props('bars')).toHaveLength(2);
    expect(chart().props('bars')[1]).toMatchObject({ volume: 20, turnover: 40 });
    expect(chart().props('period')).toBe(period);
  }
  expect(marketDataApi.dailyBars).toHaveBeenCalledTimes(1);
  wrapper.unmount();
});
