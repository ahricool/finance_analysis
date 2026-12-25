import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createMemoryHistory, createRouter } from 'vue-router';
import camelcaseKeys from 'camelcase-keys';
import { detail as rawDetail } from '../../../e2e/fixtures/stockStrategies';
import { performanceApi } from '@/api/performance';
import { tasksApi } from '@/api/tasks';
import { ref } from 'vue';
import StockStrategiesPage from '../StockStrategiesPage.vue';
import { stockStrategiesApi as api, type Detail, type Overview } from '@/api/stockStrategies';

vi.mock('@/api/performance', () => ({ performanceApi: { catalog: vi.fn() } }));
vi.mock('@/api/stockStrategies', () => ({ stockStrategiesApi: { overview: vi.fn(), detail: vi.fn(), run: vi.fn() } }));
const auth = vi.hoisted(() => ({ role: 'user' }));
vi.mock('@/composables/useAuth', () => ({ useAuth: () => ({ currentUser: ref(auth) }) }));
vi.mock('@/api/tasks', () => ({ tasksApi: { getTaskRunDetail: vi.fn() } }));
const detailFixture = () => camelcaseKeys(structuredClone(rawDetail), { deep: true, exclude: [/\.(?:US|SH|SZ|BJ)$/] }) as unknown as Detail;
function fixture(market: 'CN' | 'US'): Overview {
  return { market, items: [{ strategy: { key: 'ma_dd30', name: `${market}测试策略`, slots: 1, atr: 0, version: '1' },
    latest: { tradeDate: '2026-10-19', dailyReturn: .01, totalReturn: .02, cagr: null, maxDrawdown: -.03, exposure: 1 },
    lastRun: { status: 'failed', tradeDate: '2026-10-20', reason: '等待缺失输入' }, status: 'failed' }] } as Overview;
}
async function setup() {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/strategies', name: 'strategies', component: StockStrategiesPage },
    { path: '/strategies/:strategyKey', name: 'strategy-detail', component: StockStrategiesPage },
  ] });
  await router.push('/strategies?market=US'); await router.isReady();
  const wrapper = mount(StockStrategiesPage, { global: { plugins: [router], stubs: { DialogPortal: { template: '<div><slot /></div>' }, TradeAlertSwitch: true, PerformanceChart: true } } });
  return { router, wrapper };
}

async function selectTab(wrapper: Awaited<ReturnType<typeof setup>>['wrapper'], label: string) {
  const trigger = wrapper.findAll('[role="tab"]').find(tab => tab.text() === label)!;
  await trigger.trigger('mousedown', { button: 0 });
  await trigger.trigger('click');
  await flushPromises();
}

const research = {
  market: 'US', key: 'ma_dd30', name: '测试策略', symbols: [],
  research: { cagr_pct: 116.428, maxdd_pct: -24.07, sharpe: 2.17, calmar: 4.84, long_cagr_pct: 6.37 },
  backtest_range: { start: '2022-10-10', end: '2026-12-11' },
};

describe('stock strategy page', () => {
  beforeEach(() => {
    vi.mocked(performanceApi.catalog).mockResolvedValue([]);
    localStorage.clear(); setActivePinia(createPinia()); vi.clearAllMocks(); auth.role = 'user'; vi.spyOn(window, 'scrollTo').mockImplementation(() => {}); });
  it('shows failed date separately from the last successful return and preserves market in links', async () => {
    vi.mocked(api.overview).mockResolvedValue(fixture('US'));
    const { wrapper } = await setup(); await flushPromises();
    expect(wrapper.text()).toContain('运行失败');
    expect(wrapper.text()).toContain('2026-10-19');
    expect(wrapper.text()).toContain('2026-10-20：等待缺失输入');
    expect(wrapper.text()).toContain('+1.00%');
    expect(wrapper.get('[data-testid="strategy-row"] a').attributes('href')).toBe('/strategies?market=US&detail=ma_dd30');
    expect(wrapper.text()).not.toContain('检查本市场');
    wrapper.unmount();
  });
  it('shows audited percentage points before settlement, scopes by market and sorts missing data last', async () => {
    vi.mocked(performanceApi.catalog).mockResolvedValue([
      { ...research, market: 'CN', research: { cagr_pct: 72.56 } },
      research, { ...research, key: 'zero', research: { cagr_pct: 0 } },
    ]);
    vi.mocked(api.overview).mockImplementation(async market => {
      const item = fixture(market).items[0]!;
      return { market, items: ['missing', 'zero', 'ma_dd30'].map(key => ({
        ...item, strategy: { ...item.strategy, key }, latest: null, status: 'not_started', lastRun: null,
      })) };
    });
    const { router, wrapper } = await setup();
    const rows = () => wrapper.findAll('[data-testid="strategy-row"]').map(row => row.text());
    await router.replace('/strategies?market=US&sort=research_desc'); await flushPromises();
    expect(rows()[0]).toContain('回测年化116.43%');
    expect(rows()[0]).toContain('模拟年化—');
    expect(rows()[1]).toContain('回测年化0.00%');
    expect(rows()[2]).toContain('暂无回测数据');
    await router.replace('/strategies?market=US&sort=research_asc'); await flushPromises();
    expect(rows()[0]).toContain('回测年化0.00%');
    expect(rows()[2]).toContain('暂无回测数据');
    await router.replace('/strategies?market=CN'); await flushPromises();
    expect(wrapper.text()).toContain('回测年化72.56%');
    expect(wrapper.text()).not.toContain('116.43%');
    expect(performanceApi.catalog).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it('keeps the simulation available on catalog failure and retries from a direct detail link', async () => {
    vi.mocked(performanceApi.catalog).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce([research]);
    vi.mocked(api.overview).mockResolvedValue(fixture('US'));
    const detail = detailFixture();
    detail.latest!.cagr = null;
    detail.latest!.payload.sessions = 3;
    vi.mocked(api.detail).mockResolvedValue(detail);
    const { router, wrapper } = await setup();
    await router.push('/strategies/ma_dd30?market=US'); await flushPromises();
    const dialog = wrapper.get('[role="dialog"]');
    expect(dialog.text()).toContain('已结算 3 天');
    await selectTab(wrapper, '历史回测');
    await dialog.get('[role="alert"] button[aria-label="关闭"]').trigger('click');
    expect(dialog.text()).not.toContain('正在读取历史回测');
    await dialog.findAll('button').find(b => b.text() === '重新读取历史回测')!.trigger('click');
    await flushPromises();
    expect(dialog.text()).toContain('116.43%');
    expect(dialog.text()).toContain('-24.07%');
    expect(dialog.text()).toContain('15 年年化');
    expect(dialog.text()).not.toContain('杠杆');
    expect(dialog.get('a[href*="performance"]').attributes('href')).toBe('/strategies/performance?market=US&key=ma_dd30&env=backtest');
    expect(api.detail).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it('rejects old market responses after a fast market switch', async () => {
    let oldResolve: (r: Overview) => void = () => {};
    vi.mocked(api.overview).mockImplementation(market => market === 'US'
      ? new Promise(resolve => { oldResolve = resolve; }) : Promise.resolve(fixture('CN')));
    const { router, wrapper } = await setup();
    await router.push('/strategies?market=CN'); await flushPromises();
    oldResolve(fixture('US')); await flushPromises();
    expect(wrapper.text()).toContain('CN测试策略');
    expect(wrapper.text()).not.toContain('US测试策略');
    wrapper.unmount();
  });
  it('filters by name and status, sorts returns, and preserves query on detail and return', async () => {
    const data = fixture('US');
    data.items.push({ ...data.items[0]!, strategy: { ...data.items[0]!.strategy, key: 'second', name: '第二策略' }, status: 'success', latest: { ...data.items[0]!.latest!, totalReturn: .5 } });
    vi.mocked(api.overview).mockResolvedValue(data); vi.mocked(api.detail).mockResolvedValue(detailFixture());
    const { router, wrapper } = await setup(); await flushPromises();
    await router.replace('/strategies?market=US&sort=return_desc'); await flushPromises();
    expect(wrapper.findAll('[data-testid="strategy-row"]')[0]!.text()).toContain('第二策略');
    await router.replace('/strategies?market=US&search=测试&status=failed&sort=return_desc'); await flushPromises();
    expect(wrapper.findAll('[data-testid="strategy-row"]')).toHaveLength(1);
    await wrapper.find('[data-testid="strategy-row"] a').trigger('click'); await flushPromises();
    expect(router.currentRoute.value.query).toMatchObject({ search: '测试', status: 'failed', sort: 'return_desc' });
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="strategy-detail-metadata"]').text()).toContain('US_local_f20_s50_long_n1_a0_dd0.3_c7');
    await selectTab(wrapper, '策略规则');
    expect(wrapper.text()).toContain('最近结算股票池 1');
    const rulesText = wrapper.get('[data-testid="strategy-rules-panel"]').text();
    expect(rulesText).toContain('进场条件');
    expect(rulesText).toContain('止损条件');
    expect(rulesText).toContain('止盈条件');
    await wrapper.get('[data-slot="dialog-close"]').trigger('click'); await flushPromises();
    expect(wrapper.findAll('[data-testid="strategy-row"]')).toHaveLength(1); wrapper.unmount();
  });
  it('separates the overview, trades, plan and lazy ledger', async () => {
    vi.mocked(api.overview).mockResolvedValue(fixture('US'));
    vi.mocked(api.detail).mockResolvedValue(detailFixture());
    const { wrapper, router } = await setup();
    await router.push('/strategies?market=US&detail=ma_dd30');
    await flushPromises();
    const dialog = wrapper.get('[role="dialog"]');
    expect(dialog.text()).toContain('模拟年化');
    await selectTab(wrapper, '最近交易');
    expect(dialog.get('[data-testid="strategy-activity"]').text()).toContain('上一交易日候选');
    await selectTab(wrapper, '持仓与计划');
    expect(dialog.get('[data-testid="strategy-plan"]').text()).toContain('下个交易日计划交易');
    await selectTab(wrapper, '每日账本');
    const disclosure = dialog.get('details');
    expect(disclosure.text()).not.toContain('上一交易日候选');
    (disclosure.element as HTMLDetailsElement).open = true;
    await disclosure.trigger('toggle');
    expect(disclosure.text()).toContain('上一交易日候选');
    wrapper.unmount();
  });

  it('retains the current strategy while refreshing but clears it on strategy change', async () => {
    vi.mocked(api.overview).mockResolvedValue(fixture('US'));
    vi.mocked(api.detail).mockResolvedValueOnce(detailFixture());
    const { router, wrapper } = await setup(); await router.push('/strategies/ma_dd30?market=US'); await flushPromises();
    let finish: (d: Detail) => void = () => {};
    vi.mocked(api.detail).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    await wrapper.get('[role="dialog"]').findAll('button').find(b => b.text().includes('刷新'))!.trigger('click');
    expect(wrapper.text()).toContain(rawDetail.strategy.name);
    vi.mocked(api.detail).mockRejectedValueOnce(new Error('unavailable'));
    await router.push('/strategies/other?market=US'); await flushPromises();
    expect(wrapper.text()).not.toContain(rawDetail.strategy.name);
    finish(detailFixture()); await flushPromises();
    expect(wrapper.text()).not.toContain(rawDetail.strategy.name); wrapper.unmount();
  });
  it('tracks an admin task and refreshes on terminal status', async () => {
    auth.role = 'admin'; vi.mocked(api.overview).mockResolvedValue(fixture('US'));
    vi.mocked(api.run).mockResolvedValue({ taskId: 'check-1' });
    vi.mocked(tasksApi.getTaskRunDetail).mockResolvedValue({ status: 'completed' } as Awaited<ReturnType<typeof tasksApi.getTaskRunDetail>>);
    const { wrapper } = await setup(); await flushPromises();
    await wrapper.findAll('button').find(b => b.text() === '检查本市场')!.trigger('click'); await flushPromises();
    expect(tasksApi.getTaskRunDetail).toHaveBeenCalledWith('check-1');
    expect(api.overview).toHaveBeenCalledTimes(2); expect(wrapper.text()).toContain('检查完成'); wrapper.unmount();
  });

  it('ignores a submitted task response after switching away and back to the same market', async () => {
    auth.role = 'admin'; vi.mocked(api.overview).mockImplementation(m => Promise.resolve(fixture(m)));
    let accept: (r: { taskId: string }) => void = () => {};
    vi.mocked(api.run).mockImplementation(() => new Promise(resolve => { accept = resolve; }));
    const { router, wrapper } = await setup(); await flushPromises();
    await wrapper.findAll('button').find(b => b.text() === '检查本市场')!.trigger('click');
    await router.push('/strategies?market=CN'); await flushPromises();
    await router.push('/strategies?market=US'); await flushPromises();
    accept({ taskId: 'old-task' }); await flushPromises();
    expect(tasksApi.getTaskRunDetail).not.toHaveBeenCalled(); wrapper.unmount();
  });

});
