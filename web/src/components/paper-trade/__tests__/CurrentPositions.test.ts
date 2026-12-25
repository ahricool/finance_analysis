import { mount } from '@vue/test-utils';
import { expect, it } from 'vitest';
import AppConfirmDialog from '@/components/app/AppConfirmDialog.vue';
import CurrentPositions from '../CurrentPositions.vue';

const view = {
  account: {}, complete: true, synced_at: new Date().toISOString(),
  positions: [{ symbol: 'BTCUSDT', positionAmt: '0.0001', positionSide: 'BOTH', markPrice: '98765.12' }],
};
const render = () => mount(CurrentPositions, {
  props: { environment: 'live', connected: true, busy: false, contracts: new Map(), view },
  global: { stubs: { AppConfirmDialog: true, PaperTable: true } },
});

it('invalidates confirmation on a position change but allows mark price updates', async () => {
  const wrapper = render();
  const dialog = wrapper.getComponent(AppConfirmDialog);
  await wrapper.get('button').trigger('click');
  await wrapper.setProps({ view: { ...view, positions: [{ ...view.positions[0]!, markPrice: '95000' }] } });
  expect(dialog.props('open')).toBe(true);
  await wrapper.setProps({ view: { ...view, positions: [{ ...view.positions[0]!, positionAmt: '-0.0001' }] } });
  expect(dialog.props('open')).toBe(false);
  dialog.vm.$emit('confirm');
  expect(wrapper.emitted('closeAll')).toBeUndefined();
  expect(wrapper.text()).toContain('未提交平仓请求');
  wrapper.unmount();
});

it('submits exactly once and locks close-all for unavailable and liquidating accounts', async () => {
  const wrapper = render();
  const dialog = wrapper.getComponent(AppConfirmDialog);
  const button = wrapper.get('button');
  await button.trigger('click');
  dialog.vm.$emit('confirm');
  dialog.vm.$emit('confirm');
  expect(wrapper.emitted('closeAll')).toHaveLength(1);
  await wrapper.setProps({ connected: false });
  expect(button.attributes('disabled')).toBeDefined();
  await wrapper.setProps({ connected: true, liquidating: true });
  expect(button.attributes('disabled')).toBeDefined();
  wrapper.unmount();
});
