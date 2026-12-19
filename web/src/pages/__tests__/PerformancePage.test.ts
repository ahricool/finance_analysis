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
    await api.catalog();
    expect(get).toHaveBeenCalledWith('/api/v1/performance/strategies');
    expect(strategyNavItems[1].to).toBe('/strategies/performance');
  });
  it('shows missing venues, opens a close, and refreshes in the selected timezone', async () => {
    vi.spyOn(api,'catalog').mockResolvedValue([strategy]);
    const report = vi.spyOn(api,'report').mockResolvedValue(result);
    const wrapper = mount(PerformancePage, { global: { plugins: [createPinia()], stubs: { Curves: true } } });
    await flushPromises(); await vi.advanceTimersByTimeAsync(250); await flushPromises();
    expect(wrapper.text()).toContain('历史回测 · 暂无数据');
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
