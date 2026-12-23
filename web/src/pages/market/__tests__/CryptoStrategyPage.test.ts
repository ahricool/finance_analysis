import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import { loadBacktests, loadCatalog, loadSimulation } from '@/api/cryptoStrategy';
import CryptoStrategyPage from '../CryptoStrategyPage.vue';

vi.mock('@/api/cryptoStrategy', async (original) => ({
  ...await original<typeof import('@/api/cryptoStrategy')>(), loadBacktests: vi.fn(), loadCatalog: vi.fn(), loadSimulation: vi.fn(),
}));

it('renders code-owned historical results, detail metadata, and structured rules without requesting running accounts', async () => {
  const distribution = { min: -4, p10: -2, median: 1.5, p90: 3, max: 8 };
  const window = { trailing: { return_pct: 2.75, max_dd_pct: 1.25 }, rolling: {
    count: 20, return_pct: distribution, max_dd_pct: { ...distribution, min: 0, max: 6.5 },
  } };
  const windows = { 3: window, 5: window, 10: window };
  vi.mocked(loadBacktests).mockResolvedValue({items: [
    {
      key: 'fa_corr_swing_12h_1x',
      name: 'FA 相关性波段 12h',
      description: '每 12 小时按相关性和风险预算选择最多四个合约',
      backtest: null,
      declared_symbols: ['BTCUSDT', 'SPYUSDT'],
      research: { historical_cagr_pct: 65.94, intrabar_margin_pct: 83.42, flexible_liquidations: 0, historical_liquidations: 0, windows_3_5_10d: { flexible: windows, fixed_1x: windows }, flexible_avg_leverage: 2.17, flexible_max_leverage: 16, fixed_1x_cagr_pct: 25.23, fixed_1x_max_dd_pct: 17.66, cagr_pct: 180.52, max_dd_pct: 19.86, sharpe: 2.11, calmar: 9.09, eval_minutes: 720, scope: '相关性波段 12h M02 · 15 个合约' },
      metadata: {
        strategy_key: 'fa_corr_swing_12h_1x',
        name: 'FA 相关性波段 12h',
        research_id: 'M02_RealizedCorr_Only',
        research_round: '2026-12-11-codex-fa-1to20x-refactor/v3',
        research_url: 'https://data.ahri.cool/research/2026-11-30-futures-review-opt/',
        category: '12h 实测相关性风险预算波段',
        direction: '多空双向（单向净仓）',
        cadence: '每 12 小时重估杠杆，名义偏差达到 15% 时调仓 · 每 5 秒止损/棘轮盯市',
        universe: '15 个声明合约',
        exposure: '灵活毛敞口上限 6× · 单槽上限 42%',
        summary: '对应 2026-11-30 二次复核锁定的单擎冠军 M02。',
      },
      rules: [
        { key: 'entry', label: '进场条件', text: '每 12 小时闭合窗口评分 >= 0.40。' },
        { key: 'exit', label: '退出条件', text: '持仓评分跌破 -0.12 平仓。' },
        { key: 'stop_loss', label: '止损条件', text: '初始硬止损 3.20R。' },
        { key: 'take_profit', label: '止盈与锁盈条件', text: '3.50R 锁盈 0.30R，5.00R 追踪 2.80R。' },
      ],
    },
    { key: 'missing', name: '回测数据缺失', description: '', research: null, backtest: null },
  ]});
  const wrapper = mount(CryptoStrategyPage, { global: { stubs: { DialogPortal: { template: '<div><slot /></div>' } } } });
  await flushPromises();
  const rows = wrapper.findAll('article');
  expect(rows).toHaveLength(2);
  expect(rows[0].text()).toContain('fa_corr_swing_12h_1x');
  expect(rows[0].text()).toContain('+180.52%');
  expect(rows[0].text()).toContain('固定 1× 年化');
  expect(rows[0].findAll('dd.text-market-up').map(cell => cell.text())).toEqual(['+180.52%', '+25.23%']);
  expect(rows[0].findAll('dd.text-amber-700').map(cell => cell.text())).toContain('19.86%');
  expect(rows[0].text()).toContain('2.17× / 16×');
  expect(rows[0].text()).toContain('声明标的池 · 2');
  expect(rows[0].text()).toContain('SPYUSDT');
  expect(rows[0].text()).toContain('2.11');
  for (const value of ['65.94%', '83.42%', '0 / 0']) expect(rows[0].text()).toContain(value);
  for (const day of [3, 5, 10]) expect(rows[0].text()).toContain(day + '日收益 / 最大回撤');
  expect(rows[0].text()).toContain('2.75% / 1.25%');
  expect(rows[0].text()).toContain('滚动中位 · 20 窗');
  expect(rows[0].text()).toContain('-4.00% / 6.50%');
  expect(rows[1].text()).toContain('暂无回测数据');

  await rows[0].get('button').trigger('click');
  await flushPromises();
  expect(wrapper.get('[data-testid="strategy-detail-metadata"]').text()).toContain('M02_RealizedCorr_Only');
  expect(wrapper.get('[data-testid="strategy-detail-metadata"]').text()).toContain('fa_corr_swing_12h_1x');

  const rulesTab = wrapper.findAll('[role="tab"]').find(t => t.text() === '策略规则')!;
  await rulesTab.trigger('mousedown', { button: 0 });
  await rulesTab.trigger('click');
  await flushPromises();
  const panelText = wrapper.get('[data-testid="strategy-rules-panel"]').text();
  expect(panelText).toContain('进场条件');
  expect(panelText).toContain('退出条件');
  expect(panelText).toContain('止损条件');
  expect(panelText).toContain('止盈与锁盈条件');
  expect(panelText).toContain('初始硬止损 3.20R');

  expect(loadSimulation).not.toHaveBeenCalled();
  expect(loadCatalog).not.toHaveBeenCalled();
  wrapper.unmount();
});
