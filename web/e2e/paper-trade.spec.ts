import { expect, test } from '@playwright/test';
import { dashboardResponse } from '../tests/fixtures/dashboard';
import type { PaperSnapshot } from '../src/api/paperTrade';

const empty: PaperSnapshot = {
  connection: { status: 'NOT_CONFIGURED', stream_connected: false }, view: null,
  trade_control: { enabled: false, updated_at: null },
  strategy_switches: [],
  equity: [], orders: [], algos: [], trades: [], income: [], realized_net: null,
};

test('admin Demo page has independent status, strategy selection and no exchange traffic', async ({ page }) => {
  let selected: string | null = null;
  let snapshot: PaperSnapshot = { ...empty };
  const historyRequests: URL[] = [];
  const writes: { path: string; payload: unknown }[] = [];
  const errors: string[] = [];
  const requests: string[] = [];
  page.on('pageerror', err => errors.push(err.message));
  page.on('request', request => requests.push(request.url()));
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/v1/auth/status') return route.fulfill({ json: {
      loggedIn: true, user: { uid: 1, username: 'Tester', email: 'test@example.com', role: 'admin' },
    } });
    if (url.pathname === '/api/v1/crypto/strategy/backtests') return route.fulfill({ json: { items: [
      {
        key: 'fa_dual_alpha_beta_1x', name: 'FA 正交双引擎 1×', description: 'Alpha / Beta', backtest: 956,
        research: { cagr_pct: 48.35, max_dd_pct: 10.57, sharpe: 2.07, calmar: 4.57, eval_minutes: 240, scope: '测试组合' },
      },
    ] } });
    if (url.pathname === '/api/v1/crypto/strategy') return route.fulfill({ json: {
      selected: { paper: selected, live: null }, interval_seconds: 5,
      items: [{ key: 'fa_dual_alpha_beta_1x', name: 'FA 正交双引擎 1×', selectable: true, periods: [], paper: null, live: null, backtest: null }],
    } });
    if (url.pathname === '/api/v1/crypto/strategy/paper') {
      selected = route.request().postDataJSON().strategy;
      snapshot.strategy_switches = [{
        id: 3, time: new Date().toISOString(), equity: '5000.00', from_name: '上一策略', to_name: 'FA 正交双引擎 1×',
      }];
      return route.fulfill({ status: 204 });
    }
    if (url.pathname === '/api/v1/crypto/paper-trade/strategy-periods') return route.fulfill({ json: selected ? [{
      id: 4, strategy: selected, name: 'FA 正交双引擎 1×', started_at: '2026-06-01T00:00:00Z',
      as_of: '2026-06-02T00:00:00Z', ended_at: null, start_equity: 1000, equity: 1001,
      profit: 1, return_rate: 0.001, annualized_return: 0.44, max_drawdown: 0.01,
      duration_seconds: 86400, holding_seconds: 3600, trade_count: 2, trades_per_day: 2,
    }] : [] });
    if (url.pathname === '/api/v1/crypto/paper-trade/execution') return route.fulfill({ json: { leverages: { BTCUSDT: 20 }, fresh: true, commands: [], target: null } });
    if (url.pathname === '/api/v1/crypto/paper-trade/equity') {
      historyRequests.push(url);
      const points = [{ time: new Date(Date.now() - 3 * 86_400_000).toISOString(), equity: '4800' }, ...snapshot.equity];
      return route.fulfill({ json: { total: points.length, points } });
    }
    if (url.pathname === '/api/v1/crypto/paper-trade') return route.fulfill({ json: snapshot });
    if (url.pathname === '/api/v1/crypto/paper-trade/control') {
      if (route.request().method() === 'PUT') snapshot = { ...snapshot, trade_control: {
        enabled: route.request().postDataJSON().enabled, updated_at: new Date().toISOString(),
      } };
      return route.fulfill({ json: snapshot.trade_control });
    }
    if (url.pathname === '/api/v1/crypto/contracts') return route.fulfill({ json: { items: [], symbol: null, minutes: null, daily_current: null } });
    if (url.pathname.startsWith('/api/v1/crypto/paper-trade/') && route.request().method() !== 'GET') {
      writes.push({ path: url.pathname, payload: route.request().postDataJSON() });
      return route.fulfill({ json: { status: 'QUEUED' }, status: 202 });
    }
    return route.fulfill({ json: dashboardResponse(url) });
  });
  await page.goto('/crypto/paper-trade');
  await expect(page.getByTestId('paper-trade-page')).toBeVisible();
  await expect(page.getByTestId('demo-connection')).toContainText('未配置 Demo API');
  await expect(page.getByRole('button', { name: '核对模拟委托' })).toHaveCount(0);
  snapshot = { ...empty, connection: { status: 'CONNECTED', stream_connected: true },
    equity: [{ time: new Date(Date.now() - 7_200_000).toISOString(), equity: '4999' }, { time: new Date(Date.now() - 60_000).toISOString(), equity: '5000' }],
    view: { account: { totalMarginBalance: '5000.004', totalWalletBalance: '4999.00', availableBalance: '4800.00' },
      synced_at: new Date().toISOString(), complete: true, demo_symbols: ['BTCUSDT'], shared_symbols: ['BTCUSDT'],
      positions: [{ symbol: 'BTCUSDT', positionSide: 'BOTH', positionAmt: '0.001', source: 'EXTERNAL' }],
      open_orders: [{ symbol: 'BTCUSDT', orderId: '12345678901234567' }],
      open_algos: [{ symbol: 'BTCUSDT', algoId: '456' }] },
    orders: [{ symbol: 'BTCUSDT', orderId: '12345678901234567', status: 'NEW', side: 'BUY', type: 'LIMIT' }],
    algos: [{ symbol: 'BTCUSDT', algoId: '456', algoStatus: 'NEW', side: 'SELL' }],
    trades: [{ symbol: 'BTCUSDT', id: '111', side: 'BUY', source: 'EXTERNAL', qty: '0.001' }],
  };
  await page.getByRole('button', { name: '刷新' }).click();
  const external = page.locator('section').filter({ has: page.getByRole('heading', { name: '非策略管理仓位' }) });
  await expect(external.getByRole('cell', { name: '0.001', exact: true })).toBeVisible();
  await expect(page.getByTestId('demo-connection')).toContainText('连接正常');
  await expect(page.locator('canvas').first()).toBeVisible();
  const figure = page.locator('figure');
  await expect(figure.getByText('24小时')).toHaveAttribute('aria-pressed', 'true');
  await expect(figure).toContainText('+1.00');
  await figure.getByText('1小时', { exact: true }).click();
  await expect(figure).not.toContainText('区间权益变化');
  expect(historyRequests).toHaveLength(0);
  await figure.getByText('7天').click();
  await expect(figure).toContainText('+200.00');
  expect(historyRequests[0]?.searchParams.has('start')).toBe(true);
  await figure.getByText('全部', { exact: true }).click();
  await expect.poll(() => historyRequests.length).toBe(2);
  expect(historyRequests[1]?.search).toBe('');
  await figure.getByText('自定义').click();
  await expect(figure.getByText('开始时间')).toBeVisible();
  await figure.getByText('应用').click();
  await expect.poll(() => historyRequests.length).toBe(3);
  expect(historyRequests[2]?.searchParams.has('end')).toBe(true);
  await expect(figure.getByText('自定义')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByText('5000.00', { exact: true })).toBeVisible();
  await expect(page.getByText('策略与控制', { exact: true })).toHaveCount(0);
  await page.getByRole('tab', { name: /普通挂单/ }).click();
  await expect(page.getByText('12345678901234567', { exact: true })).toBeVisible();
  await figure.getByText('24小时').click();
  const toggle = page.getByTestId('paper-trading-switch');
  await expect(toggle).toHaveAttribute('aria-checked', 'false');
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-checked', 'true');
  const controls = page.locator('section').filter({ has: page.getByTestId('paper-trading-switch') });
  const strategy = controls.getByRole('combobox', { name: '交易策略' });
  const toggleBox = await page.getByTestId('paper-trading-switch').boundingBox();
  const strategyBox = await strategy.boundingBox();
  expect(strategyBox!.y).toBeGreaterThanOrEqual(toggleBox!.y + toggleBox!.height);
  await strategy.click();
  await page.getByRole('option', { name: 'FA 正交双引擎 1×' }).click();
  await expect.poll(() => selected).toBe('fa_dual_alpha_beta_1x');
  const records = page.getByTestId('strategy-periods');
  await expect(records.getByRole('row').last()).toContainText('+0.10%');
  await expect(records.locator('+ section h2')).toHaveText('合约杠杆');
  await expect(figure.getByTestId('equity-switch')).toContainText('上一策略 → FA 正交双引擎 1×');
  expect(writes).toHaveLength(0);
  await expect(page.getByRole('button', { name: '撤单', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: '平仓', exact: true })).toHaveCount(0);
  await expect(page.getByText('信号与执行日志', { exact: true })).toHaveCount(0);
  for (const width of [390, 768, 1024, 1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  }
  await page.goto('/crypto/strategy');
  await expect(page.getByRole('heading', { name: 'FA 正交双引擎 1×' })).toBeVisible();
  await expect(page.getByText('灵活年化', { exact: true })).toBeVisible();
  await expect(page.getByTestId('strategy-card-fa_dual_alpha_beta_1x')).toContainText('48.35%');
  expect(errors).toEqual([]);
  expect(requests.some(url => /binance\.(com|vision)/.test(url))).toBe(false);
});

test('ordinary user cannot open Demo page', async ({ page }) => {
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/v1/auth/status') return route.fulfill({ json: {
      loggedIn: true, user: { uid: 1, username: 'Tester', email: 'test@example.com', role: 'user' },
    } });
    if (url.pathname === '/api/v1/crypto/contracts') return route.fulfill({ json: { items: [], symbol: null, minutes: null, daily_current: null } });
    return route.fulfill({ json: dashboardResponse(url) });
  });
  await page.routeWebSocket('**/api/v1/crypto/contracts/ws**', socket => socket.send(JSON.stringify({ items: [], symbol: null, minutes: null, daily_current: null })));
  await page.goto('/crypto/paper-trade');
  await expect(page).toHaveURL(/\/crypto\/contracts$/);
  await expect(page.getByTestId('contracts-page')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Paper Trade', exact: true })).toHaveCount(0);
});
