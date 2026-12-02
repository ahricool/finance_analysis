import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import { readTradeAlerts, saveTradeAlerts } from '@/api/tradeAlerts';
import TradeAlertSwitch from '../TradeAlertSwitch.vue';

vi.mock('@/api/tradeAlerts', () => ({ readTradeAlerts: vi.fn(), saveTradeAlerts: vi.fn() }));

it.each(['intraday', 'paper', 'live'] as const)('persists the %s switch after an explicit toggle', async venue => {
  vi.mocked(readTradeAlerts).mockResolvedValue({ enabled: false, editable: true });
  vi.mocked(saveTradeAlerts).mockResolvedValue({ enabled: true });
  const wrapper = mount(TradeAlertSwitch, { props: { venue } });
  await flushPromises();
  const toggle = wrapper.get('[role="switch"]');
  expect(toggle.attributes('aria-checked')).toBe('false');
  await toggle.trigger('click');
  await flushPromises();
  expect(saveTradeAlerts).toHaveBeenCalledWith(venue, true);
  expect(toggle.attributes('aria-checked')).toBe('true');
  wrapper.unmount();
});
