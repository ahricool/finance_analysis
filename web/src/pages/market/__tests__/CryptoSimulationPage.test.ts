import { flushPromises, mount } from '@vue/test-utils';
import { createPinia } from 'pinia';
import { expect, it, vi } from 'vitest';
import { loadSimulation } from '@/api/cryptoStrategy';
import CryptoSimulationPage from '../CryptoSimulationPage.vue';

vi.mock('@/api/cryptoStrategy', async (original) => ({
  ...await original<typeof import('@/api/cryptoStrategy')>(), loadSimulation: vi.fn(),
}));

it('displays active and waiting portfolio accounts, open positions, polling and abort on unmount', async () => {
  vi.useFakeTimers();
  const waitingItem = {
    strategy: 'fa_dual_alpha_beta_1x', name: 'FA 正交双引擎 1×', status: 'WAITING_QUOTE', symbol: '原生合约 · 正交双引擎 50/50', portfolio: true,
    started: 1000, evaluated: 1000, quote_time: null, price: null, realized: 0, unrealized: 0,
    equity: 1000, trades: [],
  };
  const portfolioItem = {
    strategy: 'fa_corr_swing_12h_1x',
    name: 'FA 相关性波段 12h',
    symbol: '多合约 Top-4 (1.0x)',
    portfolio: true,
    metadata: {
      strategy_key: 'fa_corr_swing_12h_1x',
      name: 'FA 相关性波段 12h',
      research_id: 'M02_RealizedCorr_Only',
      research_round: '2026-12-11-codex-fa-1to20x-refactor/v3',
      category: '多尺度跨资产趋势多因子',
      direction: '多空双向（单向净仓）',
      cadence: '每 12 小时重估杠杆，名义偏差达到 15% 时调仓 · 每 5 秒止损/棘轮盯市',
      universe: '15 个声明合约',
      exposure: '灵活毛敞口上限 6×',
      summary: '12 小时相关性风险预算波段。',
    },
    rules: [
      { key: 'entry', label: '进场条件', text: '12h 评估窗口 entry_score >= 0.40。' },
      { key: 'stop_loss', label: '止损条件', text: '初始硬止损 3.20R。' },
    ],
    declared_symbols: ['BTCUSDT', 'SPYUSDT'],
      research: { fixed_1x_cagr_pct: 25.23, fixed_1x_max_dd_pct: 17.66, cagr_pct: 180.52, max_dd_pct: 19.86, sharpe: 2.11, calmar: 9.09, eval_minutes: 720, scope: '全池' },
    status: 'RUNNING',
    started: 1000,
    evaluated: 2000,
    quote_time: 2000,
    price: 2500,
    realized: 35,
    unrealized: 12.5,
    equity: 1047.5,
    open_positions: [
      { symbol: 'BTCUSDT', quantity: 0.005, entry: 90000, mark: 92500, unrealized: 12.5, stage: 1 },
    ],
    trades: [
      { symbol: 'SOLUSDT', stage: 2, opened: 1000, closed: 1500, quantity: 2, entry: 180, exit: 197.5, profit: 35, reason: 'RATCHET_TRAIL' },
      { symbol: 'BTCUSDT', stage: 1, opened: 1000, closed: 1800, quantity: 0.01, entry: 90000, exit: 92000, profit: 20, reason: 'REBALANCE_TRIM' },
    ],
  };
  vi.mocked(loadSimulation).mockResolvedValue({
    initial_equity: 1000,
    items: [portfolioItem, waitingItem, {
      ...portfolioItem, strategy: 'turtle_border_pyramid_1x', name: '海龟边界金字塔 · 1x',
      open_positions: [{ ...portfolioItem.open_positions[0], units: 2, stop_price: '90750' }],
      trades: [{ ...portfolioItem.trades[0], reason: 'CHANNEL_STOP' }],
    }],
  });
  const wrapper = mount(CryptoSimulationPage, { global: { plugins: [createPinia()], stubs: { DialogPortal: { template: '<div><slot /></div>' }, TradeAlertSwitch: true } } });
  try {
    await flushPromises();
    expect(wrapper.findAll('article')).toHaveLength(3);
    expect(wrapper.text()).toContain('声明标的池 · 2');
    expect(wrapper.text()).toContain('灵活最大回撤');
    await wrapper.get('[data-testid="sim-card-turtle_border_pyramid_1x"] button').trigger('click');
    await flushPromises();
    const tab = async (label: string) => {
      const trigger = wrapper.findAll('[role="tab"]').find(t => t.text() === label)!;
      await trigger.trigger('mousedown', { button: 0 });
      await trigger.trigger('click');
      await flushPromises();
    };
    await tab('当前持仓');
    expect(wrapper.text()).toContain('金字塔 2/3 单元');
    expect(wrapper.text()).toContain('保护价 90750.00 USDT');
    await tab('最近交易');
    expect(wrapper.text()).toContain('海龟保护止损');
    await wrapper.get('[data-slot="dialog-close"]').trigger('click');
    await wrapper.get('[data-testid="sim-card-fa_corr_swing_12h_1x"] button').trigger('click');
    await flushPromises();
    expect(wrapper.text()).toContain('FA 相关性波段 12h');
    expect(wrapper.text()).toContain('M02_RealizedCorr_Only');
    await tab('策略规则');
    expect(wrapper.get('[data-testid="strategy-rules-panel"]').text()).toContain('进场条件');
    expect(wrapper.get('[data-testid="strategy-rules-panel"]').text()).toContain('初始硬止损 3.20R');
    await tab('提醒设置');
    expect(wrapper.text()).toContain('消息通知');
    await tab('历史回测');
    expect(wrapper.text()).toContain('+180.52%');
    await tab('当前持仓');
    expect(wrapper.text()).toContain('BTCUSDT');
    expect(wrapper.text()).toContain('1档锁盈');
    await tab('最近交易');
    expect(wrapper.text()).toContain('2档峰值追踪');
    expect(wrapper.text()).toContain('调仓减仓');
    expect(wrapper.text()).toContain('等待新报价');
    expect(wrapper.text()).toContain('4.75%');
    await vi.advanceTimersByTimeAsync(5000);
    expect(loadSimulation).toHaveBeenCalledTimes(2);
  } finally {
    wrapper.unmount();
    vi.useRealTimers();
  }
  expect(vi.mocked(loadSimulation).mock.calls[0][0].aborted).toBe(true);
});
