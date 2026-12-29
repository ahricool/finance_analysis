import { mount } from '@vue/test-utils';
import { createMemoryHistory, createRouter } from 'vue-router';
import { describe, expect, it } from 'vitest';
import MarketPage from '../MarketPage.vue';

async function mountMarket(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/market/watch-list', component: { template: '<div>自选内容</div>' } },
      { path: '/market/holdings', component: { template: '<div>持仓内容</div>' } },
      { path: '/market/holdings-review', component: { template: '<div>复盘内容</div>' } },
      { path: '/market/intraday-options', component: { template: '<div>日内期权交易内容</div>' } },
      { path: '/market/style-ratios', component: { template: '<div>风格比值内容</div>' } },
      { path: '/market/heatmap', component: { template: '<div>热力图内容</div>' } },
    ],
  });
  await router.push(path);
  await router.isReady();
  return mount(MarketPage, { global: { plugins: [router] } });
}

describe('MarketPage', () => {
  it('highlights the style ratio tab', async () => {
    const wrapper = await mountMarket('/market/style-ratios?market=US');
    expect(wrapper.get('a[href="/market/style-ratios"]').attributes('data-state')).toBe('active');
  });
  it('renders market tabs with the current tab selected', async () => {
    const wrapper = await mountMarket('/market/holdings');

    expect(wrapper.text()).not.toContain('管理自选股，并维护数据库中的实际持仓。');
    expect(wrapper.get('[data-testid="module-tabs"]').attributes('aria-label')).toBe('市场页面导航');
    expect(wrapper.get('[data-testid="module-tabs"]').findAll('a')).toHaveLength(6);
    expect(wrapper.findAll('a[href="/market/watch-list"]')).toHaveLength(1);
    const holdingLinks = wrapper.findAll('a[href="/market/holdings"]');
    expect(holdingLinks).toHaveLength(1);
    expect(holdingLinks[0]?.attributes('data-state')).toBe('active');
    expect(wrapper.text()).toContain('持仓内容');
    expect(wrapper.text()).not.toContain('策略回测');
    expect(wrapper.text()).not.toContain('量化研究');
  });
});
