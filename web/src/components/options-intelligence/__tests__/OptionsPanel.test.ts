import { describe, it, expect, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia } from 'pinia';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import { useTimezoneStore } from '@/stores/timezoneStore';
import OptionsPanel from '../OptionsPanel.vue';
import { optionsIntelligenceApi } from '@/api/optionsIntelligence';
import { tasksApi } from '@/api/tasks';
vi.mock('@/api/optionsIntelligence', () => ({ optionsIntelligenceApi: { detail: vi.fn(), refresh: vi.fn() } }));
vi.mock('@/api/tasks', () => ({ tasksApi: { getTaskRunDetail: vi.fn() } }));
const mock = vi.mocked(optionsIntelligenceApi.detail);
const score = { value: null, method: 'initial_absolute_rules', confidence: 'low', evidenceCount: 0, reason: 'insufficient_protection_demand_evidence' };
function contract(expiration: string, symbol: string, dataSource = 'yfinance') {
  return { symbol, expiration, optionType: 'put', strike: 100, multiplier: 100, bid: 2, ask: 3,
    bidSize: null, askSize: null, volume: 100, openInterest: 100, oiDate: null, iv: null,
    delta: null, gamma: null, theta: null, vega: null, spread: 0.4, volumeOi: 1,
    quoteStatus: 'quote_timestamp_unknown', quoteTimestamp: null, dataSource, feedType: 'delayed',
    observedAt: '2026-10-07T18:00:00Z', notes: [], limitations: [], risk: score, volumePercentile: null, baselineDays: 0,
    premiumEstimate: null, premiumVolume: null, events: [] };
}
const stubs = { OptionsCharts: true, OptionStrategyPanel: true, RouterLink: true };
async function openData(wrapper: ReturnType<typeof mount>) {
  await wrapper.get('[data-testid="options-data-tab"]').trigger('mousedown', { button: 0, ctrlKey: false });
  await flushPromises();
}
describe('OptionsPanel', () => {
  it('keeps the strategy panel and a neutral empty state for CN without US chain requests', async () => {
    mock.mockClear();
    const wrapper = mount(OptionsPanel, { props: { symbol: '600519.SH', market: 'CN' }, global: { stubs } });
    await flushPromises();
    expect(mock).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain('暂无期权数据');
    expect(wrapper.findComponent({ name: 'OptionStrategyPanel' }).props()).toMatchObject({ symbol: '600519.SH', market: 'CN' });
    expect(wrapper.findAll('button').some(button => button.text().includes('刷新期权链'))).toBe(false);
    wrapper.unmount();
  });
  it('keeps missing scores as N/A and shows source/time limitations', async () => {
    mock.mockResolvedValue({ symbol: 'AAPL.US', latest: { symbol: 'AAPL.US', status: 'warming_up',
      scores: { bearishDemand: score, unusualActivity: score, liquidityRisk: score }, evidenceGrade: 'C',
      historyDays: 0, ivSampleCount: 0, limitations: ['quote_timestamp_unknown', 'oi_as_of_unknown'],
      contracts: [], events: [], termStructure: [], skewTerms: [] }, dailyHistory: [], events: [], analyses: [], reason: null });
    const wrapper = mount(OptionsPanel, { props: { symbol: 'AAPL.US' }, global: { stubs } });
    await openData(wrapper);
    await flushPromises();
    expect(wrapper.text()).toContain('N/A');
    expect(wrapper.text()).toContain('证据 C');
    expect(wrapper.text()).toContain('OI 数据日期未知');
    expect(wrapper.text()).toContain('报价时间未知');
    expect(mock).toHaveBeenCalledWith('AAPL.US', { view: 'official', tradeDate: undefined });
    wrapper.unmount();
  });
  it.each([
    ['exact_expiry', '实际30D到期日'],
    ['total_variance_interpolation', '两侧期限总方差插值'],
    [undefined, '计算方法未知'],
  ])('labels the actual 30D IV calculation method %s', async (iv30dMethod, label) => {
    mock.mockResolvedValueOnce({ symbol: 'AAPL.US', latest: { symbol: 'AAPL.US', status: 'ready',
      scores: null, limitations: [], iv30D: 0.3, iv30dMethod, ivSource: [] },
    dailyHistory: [], events: [], analyses: [], reason: null });
    const wrapper = mount(OptionsPanel, { props: { symbol: 'AAPL.US' }, global: { stubs } });
    await openData(wrapper);
    expect(wrapper.text()).toContain(`标准30D IV来源 N/A · ${label}`);
    wrapper.unmount();
  });
  it('shows benchmark identities and formats OI evidence times in the selected timezone', async () => {
    const knownAt = '2026-10-07T18:00:00Z';
    const evidence = { contractSymbol: 'AAPL261009P00100000', eventType: 'OI_BUILDUP_CONFIRMED',
      value: 100, severity: 75, evidenceGrade: 'B', source: 'yfinance', feedType: 'delayed', dataTime: knownAt,
      direction: 'oi_structure', explanation: '', confidence: 'medium', reference: { oiDate: '2026-10-07', knownAt } };
    mock.mockResolvedValueOnce({ symbol: 'AAPL.US', latest: { symbol: 'AAPL.US', status: 'ready',
      scores: null, limitations: [], events: [evidence] }, dailyHistory: [], analyses: [], reason: null,
      events: [{ id: 1, symbol: 'AAPL.US', eventType: evidence.eventType, contractSymbol: evidence.contractSymbol,
        tradeDate: '2026-10-07', occurredAt: knownAt, updatedAt: knownAt, dataSource: 'yfinance', feedType: 'delayed',
        initialEvidence: evidence, latestEvidence: evidence, validation: {},
        evaluation: { status: 'partial', benchmarks: { 'SPY.US': [{ days: 1, value: 0 }] } } }] });
    const pinia = createPinia();
    const timezone = useTimezoneStore(pinia);
    const originalTimezone = timezone.displayTimezone;
    timezone.setDisplayTimezone('Asia/Shanghai');
    const wrapper = mount(OptionsPanel, { props: { symbol: 'AAPL.US' }, global: {
      plugins: [pinia], stubs: { ...stubs, StockIdentity: true },
    } });
    await openData(wrapper);
    expect(wrapper.get('stock-identity-stub').attributes('code')).toBe('SPY.US');
    expect(wrapper.text()).toContain('1D 0.00%');
    expect(wrapper.text()).toContain('OI 日期 2026-10-07');
    expect(wrapper.text()).toContain('可知时间 2026/10/08 02:00');
    timezone.setDisplayTimezone('America/New_York');
    await flushPromises();
    expect(wrapper.text()).toContain('可知时间 2026/10/07 14:00');
    expect(wrapper.text()).not.toContain(knownAt);
    timezone.setDisplayTimezone(originalTimezone);
    await flushPromises();
    wrapper.unmount();
  });
  it('clears stale results when switching symbols', async () => {
    mock.mockResolvedValue({ symbol: 'AAPL.US', latest: null, dailyHistory: [], events: [], analyses: [], reason: '尚未采集 AAPL' });
    const wrapper = mount(OptionsPanel, { props: { symbol: 'AAPL.US' }, global: { stubs } });
    await openData(wrapper);
    await flushPromises();
    mock.mockResolvedValue({ symbol: 'MSFT.US', latest: null, dailyHistory: [], events: [], analyses: [], reason: '尚未采集 MSFT' });
    await wrapper.setProps({ symbol: 'MSFT.US' }); await openData(wrapper); await flushPromises();
    expect(wrapper.text()).toContain('尚未采集 MSFT');
    expect(wrapper.text()).not.toContain('尚未采集 AAPL');
    wrapper.unmount();
  });
  it('selects an available data source for each expiry and keeps a valid selection', async () => {
    const early = contract('2026-10-09', 'AAPL261009P00100000', 'alpaca');
    const shared = contract('2026-10-16', 'AAPL261016P00100000');
    const last = contract('2026-10-23', 'AAPL261023P00100000');
    mock.mockResolvedValueOnce({ symbol: 'AAPL.US', latest: { symbol: 'AAPL.US', status: 'ready', scores: null,
      contracts: [last, shared, early, { ...shared, dataSource: 'alpaca' }], limitations: [] },
    dailyHistory: [], events: [], analyses: [], reason: null });
    const wrapper = mount(OptionsPanel, { props: { symbol: 'AAPL.US' }, global: { stubs } });
    await openData(wrapper);
    const field = (label: string) => wrapper.findAllComponents(FieldSelect).find(f => f.props('label') === label)!;
    const source = () => field('数据来源（独立报价）').props('modelValue');
    expect(source()).toBe('alpaca');
    expect(wrapper.text()).toContain(early.symbol);
    field('到期日').vm.$emit('update:modelValue', shared.expiration);
    await flushPromises();
    expect(source()).toBe('alpaca');
    expect(wrapper.text()).toContain(shared.symbol);
    field('到期日').vm.$emit('update:modelValue', last.expiration);
    await flushPromises();
    expect(source()).toBe('yfinance');
    expect(wrapper.text()).toContain(last.symbol);
    wrapper.unmount();
  });
  it('formats the observed time in the contract dialog and explains excluded premiums', async () => {
    const row = { ...contract('2026-10-09', 'AAPL261009P00100000', 'alpaca'), quoteStatus: 'stale_quote',
      quoteTimestamp: '2026-10-06T19:00:00Z', notes: ['premium_excluded_quote_outside_session_or_future'] };
    mock.mockResolvedValueOnce({ symbol: 'AAPL.US', latest: { symbol: 'AAPL.US', status: 'ready',
      scores: null, contracts: [row], limitations: [] }, dailyHistory: [], events: [], analyses: [], reason: null });
    const pinia = createPinia();
    const timezone = useTimezoneStore(pinia);
    const originalTimezone = timezone.displayTimezone;
    timezone.setDisplayTimezone('Asia/Shanghai');
    const wrapper = mount(OptionsPanel, { props: { symbol: 'AAPL.US' }, global: { stubs, plugins: [pinia] } });
    await openData(wrapper);
    await wrapper.findAll('button').find(b => b.text().includes(row.symbol))!.trigger('click');
    await flushPromises();
    const dialog = () => document.body.querySelector('[role="dialog"]')?.textContent;
    expect(dialog()).toContain('alpaca · 2026/10/08 02:00');
    timezone.setDisplayTimezone('America/New_York');
    await flushPromises();
    expect(dialog()).toContain('alpaca · 2026/10/07 14:00');
    expect(wrapper.text()).toContain('报价跨交易日或晚于计算时点，未用于估算权利金');
    timezone.setDisplayTimezone(originalTimezone);
    await flushPromises();
    wrapper.unmount();
  });
  it('moves expiry selection to the available chain after a refresh', async () => {
    const detail = (expiration: string, symbol: string) => ({ symbol: 'AAPL.US', latest: {
      symbol: 'AAPL.US', status: 'warming_up', scores: { bearishDemand: score, unusualActivity: score, liquidityRisk: score },
      contracts: [contract(expiration, symbol)], limitations: [], events: [], termStructure: [], skewTerms: [],
    }, dailyHistory: [], events: [], analyses: [], reason: null });
    mock.mockResolvedValueOnce(detail('2026-10-09', 'AAPL261009P00100000'))
      .mockResolvedValueOnce(detail('2026-10-16', 'AAPL261016P00100000'));
    vi.mocked(optionsIntelligenceApi.refresh).mockResolvedValue({ taskId: 'refresh-task', status: 'pending' });
    vi.mocked(tasksApi.getTaskRunDetail).mockResolvedValue({ status: 'completed' } as Awaited<ReturnType<typeof tasksApi.getTaskRunDetail>>);
    const wrapper = mount(OptionsPanel, { props: { symbol: 'AAPL.US' }, global: { stubs } });
    await openData(wrapper);
    await flushPromises();
    expect(wrapper.text()).toContain('AAPL261009P00100000');
    await wrapper.findAll('button').find(b => b.text().includes('刷新期权链'))!.trigger('click');
    await flushPromises();
    expect(wrapper.text()).toContain('AAPL261016P00100000');
    expect(wrapper.text()).not.toContain('AAPL261009P00100000');
    wrapper.unmount();
  });
  it('inherits the list date and mode, and ignores late responses after switching', async () => {
    let finish: (response: Awaited<ReturnType<typeof optionsIntelligenceApi.detail>>) => void = () => {};
    mock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const wrapper = mount(OptionsPanel, { props: { symbol: 'AAPL.US', initialView: 'official', initialDate: '2026-10-06' }, global: { stubs } });
    await openData(wrapper);
    expect(mock).toHaveBeenLastCalledWith('AAPL.US', { view: 'official', tradeDate: '2026-10-06' });
    mock.mockResolvedValueOnce({ symbol: 'AAPL.US', latest: null, dailyHistory: [], events: [], analyses: [], reason: '今日预演暂无数据' });
    await wrapper.setProps({ initialView: 'preview', initialDate: undefined });
    await flushPromises();
    expect(mock).toHaveBeenLastCalledWith('AAPL.US', { view: 'preview', tradeDate: undefined });
    finish({ symbol: 'AAPL.US', latest: null, dailyHistory: [], events: [], analyses: [], reason: '旧日期的数据' });
    await flushPromises();
    expect(wrapper.text()).toContain('今日预演暂无数据');
    expect(wrapper.text()).not.toContain('旧日期的数据');
    wrapper.unmount();
  });
  it('marks retained preview results after a failed refresh', async () => {
    mock.mockResolvedValue({ symbol: 'AAPL.US', latest: { symbol: 'AAPL.US', status: 'warming_up',
      scores: null, limitations: [], contracts: [], refreshStatus: 'failed', refreshReason: 'provider timeout' },
    dailyHistory: [], events: [], analyses: [], reason: null });
    const wrapper = mount(OptionsPanel, { props: { symbol: 'AAPL.US', initialView: 'preview' }, global: { stubs } });
    await openData(wrapper);
    await flushPromises();
    expect(wrapper.text()).toContain('刷新失败，显示上次预演');
    expect(wrapper.text()).toContain('provider timeout');
    wrapper.unmount();
  });

  it('stops polling and reloads data when the preview budget produces a partial task', async () => {
    mock.mockResolvedValue({ symbol: 'AAPL.US', latest: null, dailyHistory: [], events: [], analyses: [], reason: '暂无预演' });
    vi.mocked(optionsIntelligenceApi.refresh).mockResolvedValue({ taskId: 'partial-task', status: 'pending' });
    vi.mocked(tasksApi.getTaskRunDetail).mockResolvedValue({ status: 'partial', message: '未完成 1' } as Awaited<ReturnType<typeof tasksApi.getTaskRunDetail>>);
    const wrapper = mount(OptionsPanel, { props: { symbol: 'AAPL.US', initialView: 'preview' }, global: { stubs } });
    await openData(wrapper);
    await flushPromises();
    const previousCalls = mock.mock.calls.length;
    await wrapper.findAll('button').find(b => b.text().includes('刷新期权链'))!.trigger('click');
    await flushPromises();
    expect(mock.mock.calls.length).toBe(previousCalls + 1);
    expect(wrapper.text()).toContain('任务已结束');
    expect(wrapper.text()).not.toContain('任务执行中，可离开页面稍后查看');
    expect(wrapper.text()).toContain('未完成 1');
    wrapper.unmount();
  });

  it('provides detailed help descriptions for all table headers and option terms', async () => {
    const { optionHelp } = await import('../help');
    for (const key of [
      '看跌保护需求', '看跌保护', '异常交易活动', '异常活动', '流动性风险',
      '标准30D ATM IV', 'IV 分位数', 'IV / RV (20D)', '25Δ Skew', '7D Skew', '30D Skew', '60D Skew',
      'Put/Call Volume', 'Put/Call 期限分布', '实际期限', 'ATM IV', 'Expected Move ($)', '计算方法', '来源',
      '类型/Strike', 'Bid / Ask', '最优可见 Size', 'Volume / OI', 'OI日期', 'IV / Delta', 'Spread / Vol:OI', '风险与来源',
      '交易日', '股票', '股价 ($)', '主要异常', '证据', '更新时间', '链覆盖与样本限制', '数据来源（独立报价）',
    ]) {
      expect(optionHelp[key]).toBeTruthy();
      expect(optionHelp[key]!.length).toBeGreaterThan(15);
    }
  });
});
