import { createMemoryHistory, createRouter } from 'vue-router';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import PerformancePage from '../PerformancePage.vue';
import PerformanceTable from '@/components/performance/PerformanceTable.vue';
import { performanceApi as api, type Report } from '@/api/performance';
import client from '@/api';
import { useTimezoneStore } from '@/stores/timezoneStore';
import { strategyNavItems } from '@/config/mainNav';

const strategy = { market: 'contract', key: 'alpha', name: '双引擎', symbols: ['BTCUSDT'] };
const result = { environments: ['simulation','backtest'], currency: 'USDT', warnings: [], reports: [{
  environment: 'simulation', mode: 'fixed', version: 'r1', count: 1, duration: 10, groups: [], trades: [{
    symbol: 'BTCUSDT', quantity: -1, duration: 10, exit_reason: '保护止损', pnl: -10,
  }],
}] } as unknown as Report;
describe('绩效分析', () => {
  beforeEach(() => {
    localStorage.clear(); setActivePinia(createPinia());
    vi.useFakeTimers({toFake: ['setTimeout','clearTimeout']});
  });
  afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });
  it('uses the authenticated API prefix and the static strategy route', async () => {
    const get = vi.spyOn(client,'get').mockResolvedValue({data: []});
    const { signal } = new AbortController();
    await api.catalog(signal);
    expect(get).toHaveBeenCalledWith('/api/v1/performance/strategies', { signal });
    expect(strategyNavItems[1].to).toBe('/strategies/performance');
  });
  it('shows missing venues, opens a close, and refreshes in the selected timezone', async () => {
    vi.spyOn(api,'catalog').mockResolvedValue([strategy]);
    const report = vi.spyOn(api,'report').mockResolvedValue(result);
    const wrapper = mount(PerformancePage, { global: { plugins: [createPinia()], stubs: { Curves: true } } });
    await flushPromises(); await vi.advanceTimersByTimeAsync(250); await flushPromises();
    expect(wrapper.text()).toContain('研究回测 · 暂无数据');
    expect(wrapper.text()).not.toContain('真实交易');
    expect(report.mock.calls[0][0].start).toMatch(/T16:00/);
    await wrapper.get('[data-testid="performance-trades"] tbody button').trigger('click');
    await flushPromises();
    expect(document.body.textContent).toContain('退出原因');
    expect(document.body.textContent).toContain('保护止损');
    useTimezoneStore().displayTimezone = 'America/New_York';
    await flushPromises(); await vi.advanceTimersByTimeAsync(250);
    expect(report.mock.calls[1][0].start).toMatch(/T0[45]:00/);
    wrapper.unmount();
  });
  it.each([
    ['paper', '各仓首次开仓权益'],
    ['live', '各仓首次开仓权益'],
    ['simulation', '参考本金'],
    ['backtest', '参考本金'],
  ])('explains the cost and contribution denominator for %s', async (environment, basis) => {
    vi.spyOn(api, 'catalog').mockResolvedValue([strategy]);
    vi.spyOn(api, 'report').mockResolvedValue({
      ...result, environments: [environment], reports: [{ ...result.reports[0]!, environment, base: 1000, cost_drag: 0.01 }],
    });
    const wrapper = mount(PerformancePage, { global: { plugins: [createPinia()], stubs: { Curves: true } } });
    await flushPromises(); await vi.advanceTimersByTimeAsync(250); await flushPromises();
    expect(wrapper.text()).toContain(`逐笔成本按${basis}折算`);
    expect(wrapper.text()).toContain(`收益贡献按${basis}逐笔折算后相加`);
    wrapper.unmount();
  });
  it.each(['CN', 'US', 'contract'])('opens full %s research and links to factor attribution', async market => {
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: {} }] });
    const factorMarket = market === 'contract' ? 'PERP' : market;
    await router.push('/strategies/performance?market=' + market + '&key=winner&env=backtest');
    const range = market === 'contract' ? { start: '2026-01-01', end: '2026-12-09' } : { start: '2022-10-10', end: '2026-12-11' };
    vi.spyOn(api,'catalog').mockResolvedValue([strategy, { ...strategy, market, key: 'winner', backtest_range: range,
      research_url: market === 'CN' ? 'https://data.ahri.cool/research/2026-12-29-fa-metrics-high-cagr/' : null,
      research_id: 'R12', research: { cagr_pct: 102.03, maxdd_pct: -24.21, long_cagr_pct: 16.37 },
      factors: [{ market: factorMarket, name: '回归', formula: 'R²', category: '趋势', key: 'fit' }] }]);
    const series = result.reports[0]!;
    const report = vi.spyOn(api,'report').mockResolvedValue({ ...result, reports: [{ ...series, environment: 'backtest',
      groups: [{ dimension: 'factor_bucket', label: '强信号', count: 1, pnl: 10 } as typeof series.groups[number]],
      trades: [{ ...series.trades[0]!, factor_bucket: '强信号', entry_score: 1.25 }] }] });
    const wrapper = mount(PerformancePage, { global: { plugins: [createPinia(), router], stubs: { Curves: true } } });
    await flushPromises(); await vi.advanceTimersByTimeAsync(250); await flushPromises();
    expect(report.mock.calls[0]?.[0]).toMatchObject({ market, key: 'winner', environment: 'backtest',
      start: market === 'contract' ? '2025-12-31T16:00:00.000Z' : '2022-10-09T16:00:00.000Z' });
    expect(wrapper.text()).toContain('主回测区间');
    expect(wrapper.text()).toContain('核心因子构成');
    for (const text of ['R12', '102.03%', '-24.21%', market === 'contract' ? '5 年灵活年化' : '15 年年化']) {
      expect(wrapper.text()).toContain(text);
    }
    if (market !== 'contract') {
      expect(wrapper.text()).toContain('单边成本 10bp');
      expect(wrapper.text()).not.toContain('线上模拟零费用');
      expect(wrapper.text()).toContain('静态成分存在幸存者偏差，2026 年数据仅供回顾');
    }
    if (market === 'CN') {
      expect(wrapper.get('a[target="_blank"]').attributes('href')).toBe('https://data.ahri.cool/research/2026-12-29-fa-metrics-high-cagr/');
    }
    expect(wrapper.get('a[href*="/strategies/factors"]').attributes('href')).toBe('/strategies/factors?market=' + factorMarket + '&factor=fit');
    const selector = wrapper.findAllComponents(FieldSelect).find(s => s.props('options').some(o => o.value === 'factor_bucket'));
    selector!.vm.$emit('update:modelValue', 'factor_bucket');
    await flushPromises();
    expect(wrapper.text()).toContain('强信号');
    await wrapper.get('[data-testid="performance-trades"] tbody button').trigger('click');
    await flushPromises();
    expect(document.body.textContent).toContain('入场因子分');
    expect(document.body.textContent).toContain('1.25');
    wrapper.unmount();
  });
  it('sorts the entire dataset first with null last both ways', async () => {
    const rows = [...Array.from({length:13},(_,i) => ({ pnl:i })),{pnl:null}];
    const wrapper = mount(PerformanceTable, {props:{rows,columns:{pnl:'收益'}}});
    const first = () => wrapper.get('tbody td').text();
    await wrapper.get('thead button').trigger('click');
    expect(first()).toBe('0.00');
    await wrapper.get('thead button').trigger('click');
    expect(first()).toBe('12.00');
    await wrapper.get('[aria-label="下一页"]').trigger('click');
    expect(wrapper.findAll('tbody td').at(-1)?.text()).toBe('—');
    wrapper.unmount();
  });
});
