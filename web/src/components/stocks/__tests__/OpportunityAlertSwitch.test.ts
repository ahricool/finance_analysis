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
  vi.mocked(apiClient.get).mockResolvedValue({ data: { enabled: false } });
});

it.each([
  ['SPY.US', false, '/api/v1/market-data/opportunity-alert/SPY.US'],
  ['BTCUSDT', true, '/api/v1/crypto/contracts/BTCUSDT/opportunity-alert'],
] as const)('persists the alert switch for %s independently of forecast', async (symbol, contract, path) => {
  const wrapper = mount(OpportunityAlertSwitch, { props: { symbol, contract } });
  await flushPromises();
  const control = wrapper.get('[role="switch"]');
  expect(apiClient.get).toHaveBeenCalledWith(path, { signal: expect.any(AbortSignal) });
  expect(control.attributes('aria-checked')).toBe('false');
  vi.mocked(apiClient.put).mockResolvedValue({ data: { enabled: true } });
  await control.trigger('click');
  await flushPromises();
  expect(apiClient.put).toHaveBeenCalledWith(path, { enabled: true });
  expect(control.attributes('aria-checked')).toBe('true');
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
