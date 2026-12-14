import { createPinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { fetchAccountEquity, type EquityHistory } from '@/api/accountEquity';
import { useTimezoneStore } from '@/stores/timezoneStore';
import EquityChart from '../EquityChart.vue';

vi.mock('@/api/accountEquity', () => ({ fetchAccountEquity: vi.fn() }));
vi.mock('vue-echarts', () => ({ default: { props: ['option'], template: '<div />' } }));

const query = vi.mocked(fetchAccountEquity);
const now = Date.parse('2026-06-09T16:00:30Z');
const points = [{ time: new Date(now - 30000).toISOString(), equity: '100' }];
function render() {
  const wrapper = mount(EquityChart, {
    props: { points, unit: 'USD', environment: 'live' },
    global: {
      plugins: [createPinia()],
      stubs: {
        AppDateTimePicker: { name: 'AppDateTimePicker', props: ['modelValue'], template: '<input :value="modelValue" />' },
      },
    },
  });
  const button = (text: string) => wrapper.findAll('button').find(b => b.text() === text)!;
  return { wrapper, button };
}

beforeEach(() => {
  localStorage.clear();
  vi.useFakeTimers();
  vi.setSystemTime(now);
  query.mockReset();
});
afterEach(() => vi.useRealTimers());

it('uses display time, includes the last minute and keeps applied history fixed on polling', async () => {
  query.mockResolvedValue({ total: 0, points: [] });
  const { wrapper, button } = render();
  await button('自定义').trigger('click');
  const [from, to] = wrapper.findAllComponents({ name: 'AppDateTimePicker' });
  expect(from.props('modelValue')).toBe('2026-06-09T00:00');
  from.vm.$emit('update:modelValue', '2026-06-12T00:00');
  await flushPromises();
  expect(button('应用').attributes('disabled')).toBeDefined();
  from.vm.$emit('update:modelValue', '2026-01-10T09:30');
  to.vm.$emit('update:modelValue', '2026-06-10T09:30');
  await flushPromises();
  useTimezoneStore().setDisplayTimezone('America/New_York');
  await flushPromises();
  expect(from.props('modelValue')).toBe('2026-01-09T20:30');
  expect(to.props('modelValue')).toBe('2026-06-09T21:30');
  await button('应用').trigger('click');
  await flushPromises();
  expect(query).toHaveBeenCalledWith('live', {
    start: '2026-01-10T01:30:00.000Z', end: '2026-06-10T01:31:00.000Z',
  }, expect.any(AbortSignal));
  await wrapper.setProps({ points: [{ time: new Date(now).toISOString(), equity: '501' }] });
  expect(query).toHaveBeenCalledTimes(1);
  expect(wrapper.text()).toContain('暂无权益记录');
  wrapper.unmount();
});

it('cancels stale ranges and keeps the newest rolling sample in sync', async () => {
  let resolve!: (result: EquityHistory) => void;
  const pending = new Promise<EquityHistory>(done => { resolve = done; });
  query.mockReturnValueOnce(pending).mockResolvedValue({ points, total: 8000 });
  const { wrapper, button } = render();
  await button('7天').trigger('click');
  expect(query.mock.calls[0][1].start).toBe('2026-06-02T16:00:30.000Z');
  await button('全部').trigger('click');
  expect(query.mock.calls[0][2].aborted).toBe(true);
  resolve({ points: [], total: 0 });
  await flushPromises();
  expect(wrapper.text()).toContain('已采样');
  await wrapper.setProps({ points: [{ ...points[0], equity: '105' }] });
  expect(wrapper.text()).toContain('105.00');
  expect(query).toHaveBeenCalledTimes(2);
  await button('24小时').trigger('click');
  expect(wrapper.text()).not.toContain('已采样');
  wrapper.unmount();
});

it('offers a retry for failed history without showing the default curve', async () => {
  query.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ points, total: 1 });
  const { wrapper, button } = render();
  await button('30天').trigger('click');
  await flushPromises();
  expect(wrapper.text()).not.toContain('100.00');
  await button('重试').trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('100.00');
  wrapper.unmount();
});

it('rejects a nonexistent New York local minute during spring forward', async () => {
  const { wrapper, button } = render();
  useTimezoneStore().setDisplayTimezone('America/New_York');
  await button('自定义').trigger('click');
  wrapper.getComponent({ name: 'AppDateTimePicker' }).vm.$emit('update:modelValue', '2026-03-08T02:30');
  await flushPromises();
  expect(wrapper.text()).toContain('夏令时');
  expect(button('应用').attributes('disabled')).toBeDefined();
  wrapper.unmount();
});

it('keeps the response fresher than the previous account poll and expires old points even when sync stalls', async () => {
  const old = { time: new Date(now - 7 * 86_400_000 + 1000).toISOString(), equity: '90' };
  query.mockResolvedValue({ points: [old, { ...points[0], equity: '110' }], total: 2 });
  const { wrapper, button } = render();
  await button('7天').trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('110.00');
  expect(wrapper.text()).toContain('+20.00');
  vi.setSystemTime(now + 10000);
  await wrapper.setProps({ points: [{ ...points[0], equity: '111' }] });
  expect(wrapper.text()).toContain('111.00');
  expect(wrapper.text()).not.toContain('区间权益变化');
  expect(query).toHaveBeenCalledTimes(1);
  wrapper.unmount();
});
