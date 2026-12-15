import { describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';
import { adapt, type Item } from '@/api/stockStrategies';
import { overview } from '../../../../e2e/fixtures/stockStrategies';
import AccountPreview from '../AccountPreview.vue';

describe('stock strategy overview', () => {
  it('separates closed entry gates from forced liquidation on a quiet account', () => {
    const item = adapt<Item>(structuredClone(overview.items[0]));
    const day = item.latest!;
    item.recentFills = [];
    day.payload.fills = [];
    day.payload.plan.candidates = [];
    day.payload.plan.market = { stockOn: false, forceOn: false, parkOn: false,
      cashOnly: true, score: 62, weakDays: 0, regime: 'RISK_ON' };
    const wrapper = mount(AccountPreview, { props: { item, day } });
    expect(wrapper.text()).toContain('近 20 个结算日无成交');
    expect(wrapper.text()).toContain('已有持仓按退出条件处理');
    expect(wrapper.text()).not.toContain('目标空仓');
  });

  it('keeps recent trades separate from the quiet settlement, holdings and conditional preemption', async () => {
    const item = adapt<Item>(structuredClone(overview.items[0]));
    const day = item.latest!;
    item.strategy.slots = 1;
    const p = day.payload;
    const code = '512800.SH';
    p.positions = { [code]: { ...p.positions['AAPL.US']!, name: '银行ETF', leg: 'park', stop: 198 } };
    p.plan.exits = { [code]: ['防御ETF让位给强势股票'] };
    p.plan.candidates = [{ ...p.plan.candidates[0]!, code: '688001.SH', name: '华兴源创', leg: 'stock', scoreLabel: 'Trend40 + 15 × R²', score: 71.256 }];
    p.blocked = [{ code, action: 'SELL', reason: '不可交易' }];
    item.recentFills = [{ ...p.fills[0]!, code, name: '银行ETF', tradeDate: '2026-10-16', leg: 'park', action: 'SELL', pnl: -123 }];
    p.fills = [];
    const wrapper = mount(AccountPreview, { props: { day, item } });
    const changes = wrapper.get('[data-testid="strategy-activity"]').text();
    expect(changes).toContain('无成交');
    expect(changes).toContain('最近成交 · 2026-10-16');
    expect(changes).toContain('已实现 -123');
    expect(changes).toContain('卖出受阻');
    expect(wrapper.text()).toContain('512800.SH - 银行ETF');
    expect(wrapper.text()).toContain('距 ATR +10.0%');
    const plan = wrapper.get('[data-testid="strategy-plan-preview"]');
    expect(plan.get('[data-testid="park-preemption"]').text()).toBe('让位卖出');
    expect(plan.text()).toContain('Trend40 + 15 × R² · 71.26');
    expect(plan.text()).toContain('防御ETF让位给强势股票');
    expect(plan.text()).toContain('688001.SH - 华兴源创');
    expect(plan.text()).toContain('现有空位 0');
    await wrapper.setProps({ expectedDate: p.plan.executionDate });
    expect(plan.text()).toContain('此前冻结计划');
    expect(plan.text()).not.toContain('下个交易日计划交易');
    await wrapper.setProps({ day: { ...day, payload: { ...p, nextIsHistorical: true, plan: { ...p.plan, status: 'PAUSED' } } } });
    expect(plan.text()).toContain('历史补算计划');
    expect(plan.text()).toContain('暂停新增');
    expect(plan.text()).not.toContain('华兴源创');
  });
});
