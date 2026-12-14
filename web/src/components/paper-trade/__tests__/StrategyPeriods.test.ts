import { createPinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { loadStrategyPeriods, type StrategyPeriod } from '@/api/cryptoStrategy';
import { useTimezoneStore } from '@/stores/timezoneStore';
import StrategyPeriods from '../StrategyPeriods.vue';

vi.mock('@/api/cryptoStrategy', () => ({ loadStrategyPeriods: vi.fn() }));
const query = vi.mocked(loadStrategyPeriods);
const active: StrategyPeriod = {
  id: 20, name: '双引擎', strategy: 'dual', started_at: '2026-06-20T00:00:00Z', ended_at: null,
  as_of: '2026-06-21T00:00:00Z', start_equity: 1000, equity: 1012, profit: 12, return_rate: 0.012,
  annualized_return: null, max_drawdown: 0.04, duration_seconds: 86400, holding_seconds: 3720,
  trade_count: 3, trades_per_day: 3,
};
const render = () => mount(StrategyPeriods, {
  props: { environment: 'paper', enabled: true },
  global: { plugins: [createPinia()] },
});
beforeEach(() => {
  localStorage.clear();
  vi.useFakeTimers();
  query.mockReset();
});
afterEach(() => vi.useRealTimers());

it('pins the current period and sorts all historical rows before paging, missing values last', async () => {
  const history = Array.from({ length: 12 }, (_, index) => ({
    ...active, id: index, name: '历史' + index, profit: index === 2 ? null : index,
    started_at: new Date(Date.UTC(2026, 5, index + 1)).toISOString(),
    ended_at: new Date(Date.UTC(2026, 5, index + 2)).toISOString(),
  }));
  query.mockResolvedValue([...history, active]);
  const wrapper = render();
  await flushPromises();
  const rows = () => wrapper.findAll('tbody tr');
  const header = wrapper.findAll('th')[1]!;
  expect(wrapper.findAll('th button')).toHaveLength(13);
  expect(rows()[0]!.text()).toContain('运行中');
  expect(rows()[0]!.findAll('td').slice(1, 8).map(cell => cell.text()))
    .toEqual(['+12.00', '+1.20%', '—', '4.00%', '1时 2分', '3', '3.00']);
  expect(rows()[1]!.text()).toContain('历史11');
  await wrapper.get('[aria-label="下一页"]').trigger('click');
  expect(rows()).toHaveLength(3);
  expect(rows()[0]!.text()).toContain('双引擎');
  await header.get('button').trigger('click');
  expect(header.attributes('aria-sort')).toBe('ascending');
  expect(rows()[1]!.text()).toContain('历史0');
  await wrapper.get('[aria-label="下一页"]').trigger('click');
  expect(rows().at(-1)!.text()).toContain('历史2');
  await header.get('button').trigger('click');
  expect(header.attributes('aria-sort')).toBe('descending');
  expect(rows()[1]!.text()).toContain('历史11');
  await wrapper.get('[aria-label="下一页"]').trigger('click');
  expect(rows().at(-1)!.text()).toContain('历史2');
  await vi.advanceTimersByTimeAsync(60_000);
  expect(rows()).toHaveLength(3);
  expect(query).toHaveBeenCalledTimes(2);
  wrapper.unmount();
});

it('keeps accounts separate, updates display timezone and distinguishes disabled trading', async () => {
  query.mockResolvedValueOnce([active]).mockResolvedValueOnce([]);
  const wrapper = render();
  await flushPromises();
  expect(wrapper.text()).toContain('2026-06-20 08:00:00 Asia/Shanghai');
  useTimezoneStore().setDisplayTimezone('America/New_York');
  await wrapper.setProps({ enabled: false });
  expect(wrapper.text()).toContain('2026-06-19 20:00:00 America/New_York');
  expect(wrapper.text()).toContain('禁止增仓');
  await wrapper.setProps({ environment: 'live' });
  await flushPromises();
  expect(query).toHaveBeenLastCalledWith('live', expect.any(AbortSignal));
  expect(wrapper.text()).toContain('暂无策略执行记录');
  expect(wrapper.text()).not.toContain('双引擎');
  wrapper.unmount();
  await vi.advanceTimersByTimeAsync(60_000);
  expect(query).toHaveBeenCalledTimes(2);
});

it('ignores late responses, distinguishes load failure from empty history and retries', async () => {
  let resolveOld!: (rows: StrategyPeriod[]) => void;
  query.mockReturnValueOnce(new Promise(resolve => { resolveOld = resolve; }))
    .mockRejectedValueOnce(new Error('暂时无法查询'))
    .mockResolvedValueOnce([{ ...active, name: '新策略' }]);
  const wrapper = render();
  await wrapper.setProps({ environment: 'live' });
  await flushPromises();
  expect(query.mock.calls[0]![1].aborted).toBe(true);
  expect(wrapper.get('[role="alert"]').text()).toContain('暂时无法查询');
  await wrapper.findAll('button').find(b => b.text() === '重试')!.trigger('click');
  await flushPromises();
  resolveOld([active]);
  await flushPromises();
  expect(wrapper.text()).toContain('新策略');
  expect(wrapper.text()).not.toContain('双引擎');
  wrapper.unmount();
});
