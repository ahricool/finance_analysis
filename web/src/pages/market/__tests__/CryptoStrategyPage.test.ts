import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import { loadBacktests, loadCatalog, loadSimulation } from '@/api/cryptoStrategy';
import CryptoStrategyPage from '../CryptoStrategyPage.vue';

vi.mock('@/api/cryptoStrategy', async (original) => ({
  ...await original<typeof import('@/api/cryptoStrategy')>(), loadBacktests: vi.fn(), loadCatalog: vi.fn(), loadSimulation: vi.fn(),
}));

it('renders code-owned historical results and missing values without requesting running accounts', async () => {
  vi.mocked(loadBacktests).mockResolvedValue({items: [
    { key: 'elite', name: 'FA 核心精选', description: '全池分层 Top-3', backtest: 429.97,
      research: { cagr_pct: 48.35, max_dd_pct: 10.57, sharpe: 2.07, calmar: 4.57, eval_minutes: 240, scope: '全池' } },
    { key: 'growth', name: 'FA 核心进取', description: 'Top-3', research: null, backtest: null },
  ]});
  const wrapper = mount(CryptoStrategyPage);
  await flushPromises();
  const rows = wrapper.findAll('article');
  expect(rows).toHaveLength(2);
  expect(rows[0].text()).toContain('+48.35%');
  expect(rows[0].text()).toContain('+429.97');
  expect(rows[0].text()).toContain('2.07');
  expect(rows[1].text()).toContain('暂无回测数据');
  expect(loadSimulation).not.toHaveBeenCalled();
  expect(loadCatalog).not.toHaveBeenCalled();
  wrapper.unmount();
});
