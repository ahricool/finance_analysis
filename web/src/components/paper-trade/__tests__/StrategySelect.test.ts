import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import { loadCatalog, selectStrategy, type Strategy } from '@/api/cryptoStrategy';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import StrategySelect from '../StrategySelect.vue';
import TradeControlCard from '../TradeControlCard.vue';

vi.mock('@/api/cryptoStrategy', () => ({ loadCatalog: vi.fn(), selectStrategy: vi.fn() }));

it('shows only the current pending period, disables it and allows switching to a reviewed strategy', async () => {
  const item = (key: string, selectable: boolean): Strategy => ({
    key, name: key, selectable, description: '', backtest: null, paper: null, live: null, periods: [],
  });
  vi.mocked(loadCatalog).mockResolvedValue({
    selected: { paper: 'M02', live: 'Turtle' }, interval_seconds: 5,
    items: [item('Dual', true), item('M02', false), item('Turtle', false)],
  });
  const wrapper = mount(StrategySelect, { props: { environment: 'paper' }, global: { stubs: { FieldSelect: true } } });
  await flushPromises();
  const select = wrapper.getComponent(FieldSelect);
  expect(select.props('modelValue')).toBe('M02');
  expect(select.props('options')).toEqual([
    { value: 'Dual', label: 'Dual', disabled: false }, { value: 'M02', label: 'M02', disabled: true },
  ]);
  expect(wrapper.text()).toContain('当前策略待验证');
  select.vm.$emit('change', 'M02');
  expect(selectStrategy).not.toHaveBeenCalled();
  select.vm.$emit('change', 'Dual');
  await flushPromises();
  expect(selectStrategy).toHaveBeenCalledWith('paper', 'Dual');
  expect(wrapper.emitted('changed')).toHaveLength(1);
  wrapper.unmount();
});

it('prevents restarting a pending period without ever blocking the off switch', async () => {
  const pending: Strategy = {
    key: 'M02', name: 'M02', selectable: false, description: '', backtest: null, paper: null, live: null, periods: [],
  };
  const active = { ...pending, key: 'Dual', name: 'Dual', selectable: true };
  vi.mocked(loadCatalog).mockResolvedValueOnce({
    selected: { paper: null, live: 'M02' }, interval_seconds: 5, items: [active, pending],
  }).mockResolvedValueOnce({
    selected: { paper: null, live: 'Dual' }, interval_seconds: 5, items: [active],
  });
  const wrapper = mount(TradeControlCard, {
    props: { environment: 'live', heading: '自动交易', enabled: true, disabled: false, status: '' },
    global: { stubs: { FieldSelect: true } },
  });
  await flushPromises();
  const toggle = wrapper.get('[data-testid="live-trading-switch"]');
  expect(toggle.attributes('disabled')).toBeUndefined();
  await wrapper.setProps({ enabled: false });
  expect(toggle.attributes('disabled')).toBeDefined();
  wrapper.getComponent(FieldSelect).vm.$emit('change', 'Dual');
  await flushPromises();
  expect(toggle.attributes('disabled')).toBeUndefined();
  expect(wrapper.text()).not.toContain('当前策略待验证');
  wrapper.unmount();
});

it('blocks enabling on a slow or failed catalog and discards a stale refresh response', async () => {
  const item: Strategy = {
    key: 'Dual', name: 'Dual', selectable: true, description: '', backtest: null, paper: null, live: null, periods: [],
  };
  const active = { selected: { paper: 'Dual', live: null }, interval_seconds: 5, items: [item] };
  let finish!: (value: typeof active) => void;
  const delayed = new Promise<typeof active>(resolve => { finish = resolve; });
  vi.mocked(loadCatalog).mockReturnValueOnce(delayed)
    .mockRejectedValueOnce(new Error('catalog unavailable'))
    .mockResolvedValueOnce(active);
  const wrapper = mount(TradeControlCard, {
    props: { environment: 'paper', heading: '自动交易', enabled: false, disabled: false, status: '' },
    global: { stubs: { FieldSelect: true, AppApiErrorAlert: true } },
  });
  const toggle = wrapper.get('[data-testid="paper-trading-switch"]');
  expect(toggle.attributes('disabled')).toBeDefined();
  await wrapper.vm.refresh();
  finish(active);
  await flushPromises();
  expect(toggle.attributes('disabled')).toBeDefined();
  await wrapper.setProps({ enabled: true });
  expect(toggle.attributes('disabled')).toBeUndefined();
  await wrapper.setProps({ enabled: false });
  await wrapper.vm.refresh();
  await flushPromises();
  expect(toggle.attributes('disabled')).toBeUndefined();
  wrapper.unmount();
});

it.each(['paper', 'live'] as const)('offers all four reviewed presets in %s', async (environment) => {
  const keys = ['fa_dual_alpha_beta_1x', 'tradfi_trend_recovery_4h_1x', 'fa_corr_swing_12h_1x', 'turtle_border_pyramid_1x'];
  vi.mocked(loadCatalog).mockResolvedValueOnce({
    selected: { paper: keys[2]!, live: keys[3]! }, interval_seconds: 5,
    items: keys.map(key => ({ key, name: key, selectable: true, description: '', backtest: null, paper: null, live: null, periods: [] })),
  });
  const wrapper = mount(StrategySelect, { props: { environment }, global: { stubs: { FieldSelect: true } } });
  await flushPromises();
  expect(wrapper.getComponent(FieldSelect).props('options')).toEqual(
    keys.map(key => ({ value: key, label: key, disabled: false })),
  );
  expect(wrapper.text()).not.toContain('待验证');
  wrapper.unmount();
});
