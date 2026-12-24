import { flushPromises, mount } from '@vue/test-utils';
import { beforeEach, expect, it, vi } from 'vitest';
import apiClient from '@/api';
import OpportunityAlertSwitch from '../detail/OpportunityAlertSwitch.vue';

const auth = vi.hoisted(() => ({ currentUser: { role: 'admin' } }));
vi.mock('@/stores/authStore', () => ({ useAuthStore: () => auth }));
vi.mock('@/api/index', () => ({ default: { get: vi.fn(), put: vi.fn() } }));

beforeEach(() => {
  vi.resetAllMocks();
  auth.currentUser.role = 'admin';
  vi.mocked(apiClient.get).mockResolvedValue({ data: { enabled_kinds: ['trend_recovery'] } });
});

it.each([
  ['SPY.US', false, '/api/v1/market-data/opportunity-alert/SPY.US'],
  ['BTCUSDT', true, '/api/v1/crypto/contracts/BTCUSDT/opportunity-alert'],
] as const)('persists the alert switch for %s independently of forecast', async (symbol, contract, path) => {
  const wrapper = mount(OpportunityAlertSwitch, { props: { symbol, contract } });
  await flushPromises();
  const controls = wrapper.findAll('[role="switch"]');
  expect(controls.map(item => item.attributes('aria-label'))).toEqual([
    '箱体突破', '突破位回测', '顺势回撤恢复', '趋势延续', '盘中关键位突破', '滚动区间主浪突破',
  ]);
  expect(wrapper.text()).not.toContain('短线机会提醒');
  expect(controls[2]!.attributes('aria-checked')).toBe('true');
  const control = controls[0]!;
  expect(apiClient.get).toHaveBeenCalledWith(path, { signal: expect.any(AbortSignal) });
  expect(control.attributes('aria-checked')).toBe('false');
  vi.mocked(apiClient.put).mockResolvedValue({ data: { enabled_kinds: ['box_breakout', 'trend_recovery'] } });
  await control.trigger('click');
  await flushPromises();
  expect(apiClient.put).toHaveBeenCalledWith(path, { kind: 'box_breakout', enabled: true });
  expect(control.attributes('aria-checked')).toBe('true');
  expect(controls[2]!.attributes('aria-checked')).toBe('true');
  expect(controls[1]!.attributes('aria-checked')).toBe('false');
  vi.mocked(apiClient.put).mockResolvedValue({ data: { enabled_kinds: ['box_breakout'] } });
  await controls[2]!.trigger('click');
  await flushPromises();
  expect(apiClient.put).toHaveBeenLastCalledWith(path, { kind: 'trend_recovery', enabled: false });
  expect(control.attributes('aria-checked')).toBe('true');
  expect(controls[2]!.attributes('aria-checked')).toBe('false');
  wrapper.unmount();
});

it('shows the shared preference read-only for a regular user', async () => {
  auth.currentUser.role = 'user';
  const wrapper = mount(OpportunityAlertSwitch, { props: { symbol: '600519.SH' } });
  await flushPromises();
  expect(wrapper.get('[role="switch"]').attributes('disabled')).toBeDefined();
  expect(apiClient.put).not.toHaveBeenCalled();
  wrapper.unmount();
});
