import { mount } from '@vue/test-utils';
import { expect, it } from 'vitest';
import ExternalPositions from '../ExternalPositions.vue';

it('shows only verified external units and does not attribute mixed account P&L or margin', async () => {
  const wrapper = mount(ExternalPositions, {
    props: { complete: true, contracts: new Map(), positions: [
      { symbol: 'AAAUSDT', source: 'STRATEGY', positionAmt: '15' },
      { symbol: 'BBBUSDT', source: 'EXTERNAL', positionAmt: '-12', entryPrice: '87' },
      { symbol: 'CCCUSDT', source: 'MIXED', positionAmt: '21', externalAmt: '4', entryPrice: '112',
        unRealizedProfit: '221', positionInitialMargin: '115' },
      { symbol: 'DDDUSDT', source: 'UNKNOWN', positionAmt: '7' },
    ] },
    global: { stubs: { ContractLink: true, ContractRowChart: true } },
  });
  const rows = wrapper.findAll('tbody tr');
  expect(rows).toHaveLength(2);
  expect(rows[0]!.text()).toContain('-12');
  expect(rows[1]!.findAll('td').slice(2, 8).map(td => td.text())).toEqual(['4', '—', '—', '—', '—', '—']);
  expect(wrapper.text()).toContain('部分持仓归属待核对');
  await wrapper.setProps({ complete: false });
  expect(wrapper.find('table').exists()).toBe(false);
  expect(wrapper.text()).toContain('等待账户同步');
});
