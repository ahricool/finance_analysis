import { createPinia } from 'pinia';
import { createMemoryHistory, createRouter } from 'vue-router';
import { afterEach, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import * as factors from '@/api/factors';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import { useMarketStore } from '@/stores/marketStore';
import FactorLibraryPage from '../FactorLibraryPage.vue';

afterEach(() => vi.restoreAllMocks());

it.each(['CN','US','PERP'])('focuses a linked %s factor and switches markets', async market => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: {} }] });
  await router.push('/strategies/factors?market=' + market + '&factor=fit');
  const target = market === 'PERP' ? 'contract' : market;
  const catalog = ['first','fit'].map(key => ({ key, name: key, version: 1, category: '趋势', mode: 'cross' as const,
    inputs: ['close'], params: {}, formula: 'R²', description: '', markets: [market], strategies: [target + '/alpha', (target === 'US' ? 'CN' : 'US') + '/other'] }));
  const fetch = vi.spyOn(factors,'fetchLibrary').mockResolvedValue({
    catalog, more: false, history: [], record: { id: '1', market, catalog, created: '2026-12-22T00:00:00Z',
      failure: null, environment: {}, plan: { hypothesis: '', start: '', split: '', horizons: [1], cost: 10, params: {} } },
  });
  const wrapper = mount(FactorLibraryPage, { global: { plugins: [createPinia(), router] } });
  await flushPromises();
  expect(fetch).toHaveBeenCalledWith(market, 0, undefined);
  expect(wrapper.get('article h2').text()).toContain('fit');
  expect(wrapper.text()).toContain('关联活跃策略');
  expect(wrapper.findAll('article a')).toHaveLength(1);
  expect(wrapper.get('article a').attributes('href')).toBe('/strategies/performance?market=' + target + '&key=alpha&env=backtest');
  const selector = wrapper.findComponent(FieldSelect);
  expect(selector.props('options').map(o => o.label)).toEqual(['A 股','美股','合约']);
  const next = market === 'US' ? 'CN' : 'US';
  selector.vm.$emit('update:modelValue', next);
  await flushPromises();
  expect(useMarketStore().market).toBe(next);
  expect(router.currentRoute.value.query.market).toBe(next);
  expect(router.currentRoute.value.query.factor).toBeUndefined();
  wrapper.unmount();
});
