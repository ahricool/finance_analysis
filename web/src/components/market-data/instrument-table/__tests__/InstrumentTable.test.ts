import { flushPromises, mount, type DOMWrapper } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import InstrumentRow from '../InstrumentRow.vue';
import InstrumentTable from '../InstrumentTable.vue';
import { tableChartPeriod } from '../state';
import StockLink from '@/components/stocks/StockLink.vue';
import { useStockDetail } from '@/composables/useStockDetail';

import { stocksApi } from '@/api/stocks';

vi.mock('@/api/stocks', () => ({
  stocksApi: { businessProfiles: vi.fn().mockResolvedValue([{ code: 'AAPL.US', text: '设计及销售智能手机。' }]) },
}));

it('batches visible stock summaries above the chart, hiding missing profiles', async () => {
  const wrapper = mount({
    components: { InstrumentRow, InstrumentTable },
    template: `<InstrumentTable><tbody>
      <InstrumentRow v-for="symbol in ['AAPL.US', 'SPY.US']" :key="symbol" :symbol="symbol">
        <td>{{ symbol }}</td><template #chart><output>图表</output></template>
      </InstrumentRow>
    </tbody></InstrumentTable>`,
  }, { global: { stubs: { LazyChartPanel: { template: '<div><slot /></div>' } } } });
  expect(stocksApi.businessProfiles).not.toHaveBeenCalled();
  await wrapper.findAll('button').find(b => b.text() === '全部展开')!.trigger('click');
  await flushPromises();
  expect(stocksApi.businessProfiles).toHaveBeenCalledExactlyOnceWith(['AAPL.US', 'SPY.US'], expect.any(AbortSignal));
  const rows = wrapper.findAll('[data-testid="instrument-chart-row"]');
  expect(rows[0]!.text()).toMatch(/主营业务.*智能手机。.*图表/);
  expect(rows[1]!.text()).toBe('图表');
  wrapper.unmount();
});

afterEach(() => { tableChartPeriod.value = '1m'; useStockDetail().close(); });

it('keeps expansion local to each table while synchronizing chart periods across tables', async () => {
  const wrapper = mount({
    components: { InstrumentRow, InstrumentTable, StockLink },
    template: `<div><section v-for="section in ['positions','ranking']" :key="section">
      <InstrumentTable><tbody><InstrumentRow v-for="id in [1,2]" :key="id" symbol="SPY.US" :row-id="id">
        <td><StockLink code="SPY.US" name="SPDR S&amp;P 500 ETF" /></td>
        <template #chart="{period}"><output>{{ period }}</output></template>
      </InstrumentRow></tbody></InstrumentTable></section></div>`,
  }, { global: { stubs: { LazyChartPanel: { template: '<div><slot /></div>' } } } });
  const [left, right] = wrapper.findAll('section');
  const button = (section: DOMWrapper<Element>, label: string) => section.findAll('button').find(b => b.text() === label)!;
  await button(left!, '全部展开').trigger('click');
  expect(left!.findAll('output').map(o => o.text())).toEqual(['1m', '1m']);
  expect(right!.find('output').exists()).toBe(false);
  await right!.get('tbody tr').trigger('click');
  await button(left!, '日').trigger('click');
  expect(wrapper.findAll('output').map(o => o.text())).toEqual(['1d', '1d', '1d']);
  await right!.get('tbody button').trigger('click');
  expect(useStockDetail().selection.value?.stock.code).toBe('SPY.US');
  expect(right!.get('tbody tr').attributes('aria-expanded')).toBe('true');
  await left!.get('tbody tr').trigger('click');
  expect(left!.findAll('output')).toHaveLength(1);
  await button(right!, '年').trigger('click');
  expect(wrapper.findAll('output').map(o => o.text())).toEqual(['1y', '1y']);
  await button(right!, '15min').trigger('click');
  expect(wrapper.findAll('output').map(o => o.text())).toEqual(['15m', '15m']);
  expect(wrapper.findAll('[aria-label="K 线周期"]').every(group => !group.text().includes('K 线周期'))).toBe(true);
  await button(left!, '全部收起').trigger('click');
  expect(left!.find('[data-testid="instrument-chart-row"]').exists()).toBe(false);
  expect(right!.get('tbody tr').attributes('aria-expanded')).toBe('true');
  wrapper.unmount();
});
