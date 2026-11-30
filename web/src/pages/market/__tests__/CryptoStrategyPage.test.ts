import { flushPromises, mount } from '@vue/test-utils';
import { createPinia } from 'pinia';
import { expect, it, vi } from 'vitest';
import { loadCatalog } from '@/api/cryptoStrategy';
import CryptoStrategyPage from '../CryptoStrategyPage.vue';

vi.mock('@/api/cryptoStrategy', async (original) => ({
  ...await original<typeof import('@/api/cryptoStrategy')>(), loadCatalog: vi.fn(),
}));

it('renders research metrics for FA-core presets and preserves legacy presets', async () => {
  vi.mocked(loadCatalog).mockResolvedValue({
    interval_seconds: 5,
    selected: { paper: 'fa_core_elite_1x', live: null },
    items: [
      {
        key: 'fa_core_elite_1x',
        name: 'FA 核心精选 1x',
        description: '全池分层 Top-3',
        backtest: 429.97,
        paper: 18.5,
        live: null,
        research: {
          cagr_pct: 48.35,
          max_dd_pct: 10.57,
          sharpe: 2.07,
          calmar: 4.57,
          eval_minutes: 240,
          scope: '全池 19 合约分层 Top-3（1.0× 无杠杆）',
        },
        parameters: {
          symbol: 'ETHUSDT',
          notional: '100',
          stop_pct: '8',
          max_loss: '250',
          leverage_limit: 2,
          portfolio: true,
          max_gross_leverage: 1.0,
          top_k: 3,
          sl_r: '2.30',
          t1_trig_r: '2.15',
          t1_lock_r: '0.35',
          t2_trig_r: '3.65',
          trail_r: '1.55',
        },
        periods: [],
      },
      {
        key: 'ema_cross',
        name: 'EMA Cross',
        description: 'ETHUSDT · 闭合 5 分钟 EMA 9/21 交叉',
        backtest: null,
        paper: null,
        live: null,
        research: null,
        parameters: { symbol: 'ETHUSDT', notional: '100', stop_pct: '2', max_loss: '10', leverage_limit: 10 },
        periods: [],
      },
    ],
  });

  const wrapper = mount(CryptoStrategyPage, { global: { plugins: [createPinia()] } });
  await flushPromises();
  expect(wrapper.text()).toContain('FA 核心精选 1x');
  expect(wrapper.text()).toContain('年化 +48.35%');
  expect(wrapper.text()).toContain('429.97 USDT');
  expect(wrapper.text()).toContain('Paper 使用中');
  expect(wrapper.text()).toContain('Sharpe 2.07');
  expect(wrapper.text()).toContain('EMA Cross');
});
