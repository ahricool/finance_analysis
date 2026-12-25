import { expect, test } from '@playwright/test';
import type { LiveSnapshot } from '../src/api/liveTrade';
import { dashboardResponse } from '../tests/fixtures/dashboard';

const base = '/api/v1/crypto/live-trade';
const initial: LiveSnapshot = {
  environment: 'LIVE', control: { enabled: false, updated_at: null },
  connection: { status: 'CONNECTED', stream_connected: true },
  view: {
    account: { totalMarginBalance: '1025.50', totalWalletBalance: '1000.00' },
    balances: [{ asset: 'USDT', balance: '1000.00' }],
    positions: [{ symbol: 'BTCUSDT', direction: 'LONG', positionAmt: '0.001', source: 'EXTERNAL' }],
    open_orders: [{ symbol: 'BTCUSDT', orderId: '101', status: 'NEW', source: 'EXTERNAL' }],
    open_algos: [{ symbol: 'BTCUSDT', algoId: '102', algoStatus: 'NEW' }],
    complete: true, synced_at: new Date().toISOString(),
  },
  strategy_switches: [
    { id: 1, time: new Date(Date.now() - 100_000).toISOString(), equity: '999', from_name: '甲', to_name: '乙' },
    { id: 2, time: new Date(Date.now() - 80_000).toISOString(), equity: '1010', from_name: '乙', to_name: '丙' },
  ],
  equity: [{ time: new Date(Date.now() - 60_000).toISOString(), equity: '1025.50' }], orders: [], algos: [], trades: [{ symbol: 'BTCUSDT', id: '123', side: 'BUY', source: 'EXTERNAL' }],
  income: [], realized_net: '25.50', control_events: [], strategy_count: 0,
};
test('live account switch requires confirmation and is persisted through the FA API', async ({ page }) => {
  let state = structuredClone(initial);
  let fail = false;
  let selected: string | null = null;
  const mutations: string[] = [];
  const requests: string[] = [];
  page.on('request', request => requests.push(request.url()));
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === '/api/v1/auth/status') return route.fulfill({ json: {
      loggedIn: true, user: { uid: 5, username: 'Admin', email: 'test@example.com', role: 'admin' },
    } });
    if (path === '/api/v1/crypto/strategy') return route.fulfill({ json: {
      items: [{ key: 'fa_dual_alpha_beta_1x', name: 'FA 正交双引擎 1×', selectable: true }], selected: { live: selected, paper: null },
    } });
    if (path === '/api/v1/crypto/strategy/live') {
      selected = route.request().postDataJSON().strategy;
      return route.fulfill({ status: 204 });
    }
    if (path === '/api/v1/crypto/contracts') return route.fulfill({ json: { items: [], symbol: null } });
    if (url.pathname === '/api/v1/crypto/live-trade/strategy-periods') return route.fulfill({ json: selected ? [{
      id: 4, strategy: selected, name: 'FA 正交双引擎 1×', started_at: '2026-06-01T00:00:00Z',
      as_of: '2026-06-02T00:00:00Z', ended_at: null, start_equity: 1000, equity: 1001,
      profit: 1, return_rate: 0.001, annualized_return: 0.44, max_drawdown: 0.01,
      duration_seconds: 86400, holding_seconds: 3600, trade_count: 2, trades_per_day: 2,
    }] : [] });
    if (path === base + '/execution') return route.fulfill({ json: { leverages: { ETHUSDT: 20 }, fresh: true, commands: [], target: null } });
    if (path === base) return route.fulfill({ json: state });
    if (path === base + '/control') {
      if (route.request().method() === 'PUT') {
        mutations.push(path);
        if (fail) return route.fulfill({ status: 409, json: { detail: '模拟更新失败' } });
        state = { ...state, control: { enabled: route.request().postDataJSON().enabled, updated_at: new Date().toISOString() } };
      }
      return route.fulfill({ json: state.control });
    }
    return route.fulfill({ json: dashboardResponse(url) });
  });
  await page.goto('/crypto/live-trade');
  await expect(page.getByTestId('live-trade-page')).toBeVisible();
  const external = page.locator('section').filter({ has: page.getByRole('heading', { name: '非策略管理仓位' }) });
  await expect(external.getByRole('cell', { name: '0.001', exact: true })).toBeVisible();
  await expect(page.getByTestId('live-switch-status')).toContainText('自动交易已关闭');
  const controls = page.locator('section').filter({ has: page.getByTestId('live-trading-switch') });
  const strategy = controls.getByRole('combobox', { name: '交易策略' });
  const toggleBox = await page.getByTestId('live-trading-switch').boundingBox();
  const strategyBox = await strategy.boundingBox();
  expect(strategyBox!.y).toBeGreaterThanOrEqual(toggleBox!.y + toggleBox!.height);
  await strategy.click();
  await page.getByRole('option', { name: 'FA 正交双引擎 1×' }).click();
  await expect.poll(() => selected).toBe('fa_dual_alpha_beta_1x');
  const records = page.getByTestId('strategy-periods');
  await expect(records.getByRole('row').last()).toContainText('+0.10%');
  await expect(records.locator('+ section h2')).toHaveText('合约杠杆');
  const toggle = page.getByRole('switch', { name: '自动交易' });
  await expect(toggle).toHaveAttribute('aria-checked', 'false');
  await expect(page.locator('figure canvas')).toBeVisible();
  await expect(page.getByTestId('equity-switch')).toContainText('乙 → 丙');
  await page.getByRole('button', { name: '上一次策略切换' }).click();
  await expect(page.getByTestId('equity-switch')).toContainText('甲 → 乙');
  await expect(page.locator('figcaption')).toContainText('USDT / USD');
  await expect(page.getByText('1025.50', { exact: true })).toBeVisible();
  await expect(page.getByText('Binance · LIVE · 真实账户')).toBeVisible();
  await toggle.click();
  await page.getByRole('button', { name: '确认开启' }).click();
  await expect(toggle).toHaveAttribute('aria-checked', 'true');
  await expect(page.getByTestId('live-switch-status')).toContainText('策略自动交易已启用');
  await page.reload();
  await expect(toggle).toHaveAttribute('aria-checked', 'true');
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-checked', 'false');
  fail = true;
  await toggle.click();
  await page.getByRole('button', { name: '确认开启' }).click();
  await expect(page.getByRole('alert')).toBeVisible();
  await expect(toggle).toHaveAttribute('aria-checked', 'false');
  expect(mutations).toEqual([base + '/control', base + '/control', base + '/control']);
  for (const label of ['平仓', '撤单', '下单', '买入', '卖出', '设置止损']) {
    await expect(page.getByRole('button', { name: label, exact: true })).toHaveCount(0);
  }
  for (const width of [390, 768, 1024, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  expect(requests.some(url => /binance\.(com|vision)/.test(url))).toBe(false);
});

test('ordinary user cannot access live account data', async ({ page }) => {
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/v1/auth/status') return route.fulfill({ json: {
      loggedIn: true, user: { uid: 5, username: 'User', email: 'test@example.com', role: 'user' },
    } });
    if (url.pathname === '/api/v1/crypto/contracts') return route.fulfill({ json: { items: [], symbol: null, minutes: null, daily_current: null } });
    if (url.pathname.startsWith(base)) throw new Error('Non-admin attempted Live API');
    return route.fulfill({ json: dashboardResponse(url) });
  });
  await page.routeWebSocket('**/api/v1/crypto/contracts/ws**', socket => socket.send(JSON.stringify({ items: [], symbol: null, minutes: null, daily_current: null })));
  await page.goto('/crypto/live-trade');
  await expect(page).toHaveURL(/\/crypto\/contracts$/);
  await expect(page.getByTestId('contracts-page')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Live Trade', exact: true })).toHaveCount(0);
});

for (const env of ['paper', 'live'] as const) {
  test(`${env} allows only disabling via verified control state if snapshots fail`, async ({ page }) => {
    const endpoint = '/api/v1/crypto/' + env + '-trade';
    let enabled = true;
    const writes: boolean[] = [];
    const reads: boolean[] = [];
    await page.route('**/api/v1/**', async route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/api/v1/auth/status') return route.fulfill({ json: {
        loggedIn: true, user: { uid: 1, username: 'Tester', role: 'admin' },
      } });
      if (url.pathname === endpoint) return route.fulfill({ status: 503, json: { detail: '快照不可用' } });
      if (url.pathname === endpoint + '/control') {
        if (route.request().method() === 'PUT') {
          enabled = route.request().postDataJSON().enabled;
          writes.push(enabled);
        } else reads.push(enabled);
        return route.fulfill({ json: { enabled, updated_at: null } });
      }
      if (url.pathname === endpoint + '/strategy-periods') return route.fulfill({ json: [] });
      if (url.pathname === endpoint + '/execution') return route.fulfill({ json: {
        fresh: false, leverages: {}, commands: [], target: null,
      } });
      if (url.pathname === '/api/v1/crypto/strategy') return route.fulfill({ json: {
        selected: { paper: null, live: null }, items: [],
      } });
      if (url.pathname === '/api/v1/crypto/contracts') return route.fulfill({ json: { items: [] } });
      return route.fulfill({ json: dashboardResponse(url) });
    });
    await page.goto('/crypto/' + env + '-trade');
    const toggle = page.getByTestId(env + '-trading-switch');
    await expect(toggle).toBeChecked();
    await expect(toggle).toBeEnabled();
    await toggle.click();
    await expect(toggle).not.toBeChecked();
    await expect(toggle).toBeDisabled();
    expect(writes).toEqual([false]);
    expect(reads[0]).toBe(true);
    expect(reads).toContain(false);
    await page.route('**' + endpoint + '/control', route => route.fulfill({ status: 503, json: {} }));
    await page.reload();
    await expect(page.getByTestId(env + '-switch-status')).toContainText('状态未知');
    await expect(toggle).toBeDisabled();
    expect(writes).toEqual([false]);
  });

  test(`${env} unified leverage slider confirms the entire strategy pool and reports partial results`, async ({ page }) => {
    const endpoint = '/api/v1/crypto/' + env + '-trade';
    const writes: Record<string, unknown>[] = [];
    let batch: { request_id: string; leverage: number; items: { symbol: string; status: string; reason: string | null }[] } | null = null;
    await page.route('**/api/v1/**', async route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/api/v1/auth/status') return route.fulfill({ json: {
        loggedIn: true, user: { uid: 1, username: 'Tester', role: 'admin' },
      } });
      if (url.pathname === endpoint + '/strategy-periods') return route.fulfill({ json: [] });
      if (url.pathname === endpoint + '/execution') return route.fulfill({ json: {
        fresh: true, leverages: { ETHUSDT: batch ? 2 : 20, BTCUSDT: 5, OUTSIDEUSDT: 8 },
        strategy_symbols: ['BTCUSDT', 'ETHUSDT'], leverage_batch: batch, commands: [],
        target: { targets: { BTCUSDT: { weight: '0.2' }, ETHUSDT: { weight: '-0.2' } } },
      } });
      if (url.pathname === endpoint + '/leverage/batch') {
        const payload = route.request().postDataJSON();
        writes.push(payload);
        batch = { request_id: payload.request_id, leverage: payload.leverage, items: [
          { symbol: 'ETHUSDT', status: 'CONFIRMED', reason: null },
          { symbol: 'BTCUSDT', status: 'FAILED', reason: '交易所拒绝调整' },
        ] };
        return route.fulfill({ status: 202, json: batch });
      }
      if (url.pathname === endpoint) return route.fulfill({ json: {
        ...initial, trade_control: { enabled: false, updated_at: null }, strategies: [], intents: [],
      } });
      if (url.pathname === '/api/v1/crypto/strategy') return route.fulfill({ json: {
        selected: { paper: null, live: null }, items: [],
      } });
      if (url.pathname === '/api/v1/crypto/contracts') return route.fulfill({ json: { items: [] } });
      return route.fulfill({ json: dashboardResponse(url) });
    });
    await page.goto('/crypto/' + env + '-trade');
    await page.getByText('控制说明', { exact: true }).click();
    await expect(page.getByText('开仓、减仓和保护止损跟随所选策略模型。', { exact: false })).toBeVisible();
    const panel = page.locator('section').filter({ has: page.getByRole('heading', { name: '合约杠杆', exact: true }) });
    await expect(panel.getByRole('row').filter({ hasText: 'BTCUSDT' }).getByRole('cell').last()).toHaveText('100.00');
    await expect(panel.getByRole('row').filter({ hasText: 'ETHUSDT' }).getByRole('cell').last()).toHaveText('—');
    const button = panel.getByRole('button', { name: '统一调整杠杆' });
    const slider = panel.getByRole('slider', { name: '目标杠杆' });
    await expect(panel.getByRole('combobox')).toHaveCount(0);
    await expect(slider).toHaveAttribute('min', '1');
    await expect(slider).toHaveAttribute('max', '10');
    await expect(slider).toHaveAttribute('step', '1');
    await slider.press('Home');
    await slider.press('ArrowRight');
    await expect(slider).toHaveValue('2');
    await button.click();
    const dialog = page.getByRole('alertdialog');
    await expect(dialog).toContainText(env === 'live' ? '真实账户' : 'Demo 账户');
    await expect(dialog).toContainText('BTCUSDT、ETHUSDT');
    await expect(dialog).not.toContainText('OUTSIDEUSDT');
    await dialog.getByRole('button', { name: '取消' }).click();
    expect(writes).toEqual([]);
    await button.click();
    await dialog.getByRole('button', { name: '确认调整' }).click();
    await expect(panel.getByRole('status').filter({ hasText: '已确认 1/2' })).toContainText('未成功 1');
    await expect(panel).toContainText('BTCUSDT · 交易所拒绝调整');
    await expect(panel.getByRole('row').filter({ hasText: 'ETHUSDT' }).getByRole('cell').last()).toHaveText('-40.00');
    await expect(panel.getByRole('row').filter({ hasText: 'BTCUSDT' }).getByRole('cell').last()).toHaveText('100.00');
    expect(writes).toEqual([{ symbols: ['BTCUSDT', 'ETHUSDT'], leverage: 2, request_id: expect.any(String) }]);
  });
}

for (const env of ['live', 'paper'] as const) {
  test(`${env} shows fills and requires confirmation for all positions before switching`, async ({ page }) => {
    const endpoint = `/api/v1/crypto/${env}-trade`;
    const state = structuredClone(initial);
    const view = state.view!;
    view.positions[0]!.unRealizedProfit = '-12.345600';
    view.positions.push({ symbol: 'ETHUSDT', direction: 'SHORT', positionAmt: '-2', unRealizedProfit: '2.58', source: 'STRATEGY' });
    const fill = { ...state.trades[0], orderId: '12345678901234567890', commission: '0.01', commissionAsset: 'USDT' };
    state.trades = [
      { ...fill, qty: '0.3', price: '30000', realizedPnl: '2.58' },
      { ...fill, id: '124', qty: '0.1', price: '30004', realizedPnl: '-0.58' },
    ];
    state.trades.push({ symbol: 'ETHUSDT', id: '999', side: 'SELL', realizedPnl: '-1' });
    const writes: unknown[] = [];
    state.control.enabled = true;
    await page.route('**/api/v1/**', route => {
      const url = new URL(route.request().url());
      const path = url.pathname;
      if (path === '/api/v1/auth/status') return route.fulfill({ json: {
        loggedIn: true, user: { uid: 1, username: 'Tester', role: 'admin' },
      } });
      if (path === endpoint) return route.fulfill({ json: { ...state, trade_control: state.control } });
      if (path === endpoint + '/close-all') {
        writes.push(route.request().postDataJSON());
        state.control = { enabled: false, updated_at: new Date().toISOString(), liquidating: true };
        return route.fulfill({ status: 202, json: state.control });
      }
      if (path === endpoint + '/strategy-periods') return route.fulfill({ json: [] });
      if (path === endpoint + '/execution') return route.fulfill({ json: {
        fresh: true, leverages: {}, target: null, commands: [{ action: 'CHECK', payload: {}, symbol: 'ETHUSDT' }],
      } });
      if (path === '/api/v1/crypto/strategy') return route.fulfill({ json: {
        selected: { paper: null, live: null }, items: [{ key: 'test', name: '测试策略', selectable: true }],
      } });
      if (path === '/api/v1/crypto/contracts') return route.fulfill({ json: { items: [] } });
      return route.fulfill({ json: dashboardResponse(url) });
    });
    await page.goto(`/crypto/${env}-trade`);
    const panel = page.locator('section').filter({ has: page.getByRole('heading', { name: /当前持仓/ }) });
    const button = panel.getByRole('button', { name: '一键平仓' });
    await expect(button).toBeEnabled();
    await expect(panel.getByRole('columnheader').nth(2)).toHaveText(/数量/);
    await expect(panel.getByRole('columnheader').nth(3)).toHaveText(/未实现盈亏/);
    await expect(panel.getByText('-12.3456')).toHaveClass(/text-market-down/);
    await expect(panel.getByText('+2.58')).toHaveClass(/text-market-up/);
    await expect(page.getByRole('tabpanel').getByText('买入')).toHaveClass(/text-market-up/);
    await expect(page.getByRole('tabpanel').getByText('卖出')).toHaveClass(/text-market-down/);
    const activity = page.getByRole('tabpanel');
    await expect(activity.locator('tbody tr')).toHaveCount(2);
    for (const text of ['0.4', '30001', '+2.00', '0.02 USDT']) {
      await expect(activity.getByRole('cell', { name: text, exact: true })).toBeVisible();
    }
    await activity.getByRole('button', { name: /查看 BTCUSDT 订单 .* 的 2 笔成交/ }).click();
    const fills = page.getByRole('dialog', { name: /逐笔成交/ });
    await expect(fills).toContainText('12345678901234567890');
    await expect(fills.getByRole('cell', { name: '124', exact: true })).toBeVisible();
    await expect(fills.getByRole('cell', { name: '123', exact: true })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(fills).toHaveCount(0);
    await expect(activity.getByTestId('instrument-chart-row')).toHaveCount(0);
    for (const label of ['资产余额', '执行记录', '交易开关变更记录', '普通订单', '条件订单']) {
      await expect(page.getByText(label, { exact: true })).toHaveCount(0);
    }
    await button.click();
    const dialog = page.getByRole('alertdialog');
    await expect(dialog).toContainText(env === 'live' ? '真实账户' : 'Demo 账户');
    await expect(dialog).toContainText('全部 2 笔持仓');
    await expect(dialog).toContainText('手动仓位');
    await dialog.getByRole('button', { name: '取消' }).click();
    expect(writes).toEqual([]);
    await button.click();
    await dialog.getByRole('button', { name: '确认市价全平' }).click();
    await expect(panel.getByRole('button', { name: '清仓核对中' })).toBeDisabled();
    await expect(page.getByRole('combobox', { name: '交易策略' })).toBeDisabled();
    expect(writes).toEqual([{ confirmed: true, synced_at: view.synced_at, positions: [
      { symbol: 'BTCUSDT', position_side: 'BOTH', amount: '0.001' },
      { symbol: 'ETHUSDT', position_side: 'BOTH', amount: '-2' },
    ] }]);
    view.positions = [];
    view.open_orders = [];
    view.open_algos = [];
    state.control.liquidating = false;
    await expect(panel).toContainText('已核对空仓');
    await expect(button).toBeDisabled();
    await expect(page.getByRole('combobox', { name: '交易策略' })).toBeEnabled();
    await expect(page.getByTestId(env + '-trading-switch')).not.toBeChecked();

    state.trades = [
      ...Array.from({ length: 10 }, (_, i) => ({ ...fill, id: String(i), orderId: String(100 + i), qty: '1' })),
      ...Array.from({ length: 138 }, (_, i) => ({ ...fill, id: String(500 + i), qty: '0.1', price: '30000' })),
    ];
    await page.getByRole('button', { name: '刷新' }).click();
    await expect(activity.getByRole('button', { name: '下一页' })).toBeEnabled();
    const count = activity.getByRole('columnheader', { name: /成交笔数/ });
    await count.getByRole('button').first().click();
    await expect(count).toHaveAttribute('aria-sort', 'ascending');
    await count.getByRole('button').first().click();
    await expect(count).toHaveAttribute('aria-sort', 'descending');
    const first = activity.locator('tbody tr').first();
    await expect(first).toContainText('13.8');
    await first.getByRole('button', { name: /138 笔成交/ }).click();
    await expect(fills).toContainText('共 138 笔');
    await fills.getByRole('button', { name: '下一页' }).click();
    await expect(fills.getByRole('cell', { name: '510', exact: true })).toBeVisible();
    for (const width of [390, 768, 1024, 1280, 1440, 1920]) {
      await page.setViewportSize({ width, height: 800 });
      await expect.poll(() => fills.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      await expect.poll(() => fills.evaluate(el => el.getBoundingClientRect().width <= innerWidth)).toBe(true);
    }
    await page.keyboard.press('Escape');
  });
}
