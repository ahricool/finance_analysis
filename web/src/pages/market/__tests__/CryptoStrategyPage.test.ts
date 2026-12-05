import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import { loadBacktests, loadCatalog, loadSimulation } from '@/api/cryptoStrategy';
import CryptoStrategyPage from '../CryptoStrategyPage.vue';

vi.mock('@/api/cryptoStrategy', async (original) => ({
  ...await original<typeof import('@/api/cryptoStrategy')>(), loadBacktests: vi.fn(), loadCatalog: vi.fn(), loadSimulation: vi.fn(),
}));

it('renders code-owned historical results, detail metadata, and structured rules without requesting running accounts', async () => {
  vi.mocked(loadBacktests).mockResolvedValue({items: [
    {
      key: 'fa_corr_swing_12h_1x',
      name: 'FA 相关性波段 12h',
      description: '每 12 小时按相关性和风险预算选择最多四个合约',
      backtest: 429.97,
      research: { cagr_pct: 133.10, max_dd_pct: 11.39, sharpe: 3.16, calmar: 11.69, eval_minutes: 720, scope: 'FA19 相关性波段 Top-4' },
      metadata: {
        strategy_key: 'fa_corr_swing_12h_1x',
        name: 'FA 相关性波段 12h',
        research_id: 'M02_RealizedCorr_Only',
        research_round: '2026-11-30-futures-review-opt',
        research_url: 'https://data.ahri.cool/research/2026-11-30-futures-review-opt/',
        category: '12h 实测相关性风险预算波段',
        direction: '多空双向（单向净仓）',
        cadence: '每 12 小时整点评估选仓 · 每 5 秒止损/棘轮盯市',
        universe: '全 19 共同可交易合约分层 · Top-4',
        exposure: '总敞口上限 1.00× · 单槽上限 42%',
        summary: '对应 2026-11-30 二次复核锁定的单擎冠军 M02。',
      },
      rules: [
        { key: 'entry', label: '进场条件', text: '每 12 小时闭合窗口评分 >= 0.28。' },
        { key: 'exit', label: '退出条件', text: '持仓评分跌破 -0.12 平仓。' },
        { key: 'stop_loss', label: '止损条件', text: '初始硬止损 3.20R。' },
        { key: 'take_profit', label: '止盈与锁盈条件', text: '3.50R 锁盈 0.30R，5.00R 追踪 2.80R。' },
      ],
    },
    { key: 'growth', name: 'FA 核心进取', description: 'Top-3', research: null, backtest: null },
  ]});
  const wrapper = mount(CryptoStrategyPage, { global: { stubs: { DialogPortal: { template: '<div><slot /></div>' } } } });
  await flushPromises();
  const rows = wrapper.findAll('article');
  expect(rows).toHaveLength(2);
  expect(rows[0].text()).toContain('fa_corr_swing_12h_1x');
  expect(rows[0].text()).toContain('+133.10%');
  expect(rows[0].text()).toContain('+429.97');
  expect(rows[0].text()).toContain('3.16');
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
