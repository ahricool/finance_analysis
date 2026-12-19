import { expect, test } from '@playwright/test';
import { dashboardResponse } from '../tests/fixtures/dashboard';

for (const view of ['simulation', 'strategy']) {
  test(`${view} shows comparable account performance in full-width strategy rows`, async ({ page }, testInfo) => {
    const start = Date.UTC(2025, 11, 1);
    const items = ['FA 正交双引擎 1×', 'FA 相关性波段 12h', '海龟边界金字塔'].map((name, i) => ({
      key: 'preset' + i, strategy: 'preset' + i, name, symbol: '原生合约 Top-3', status: 'RUNNING',
      started: start, evaluated: start + 365 * 86_400_000, quote_time: null, price: null,
      equity: 1100 - i * 45, realized: 40 - i * 45, unrealized: 60, trades: [], open_positions: [],
      parameters: { scope_symbol: '原生合约 Top-3', eval_minutes: 240 }, periods: [],
      description: '在共同可交易的合约中按策略窗口选仓。', backtest: 62, paper: null, live: null,
      metadata: {
        strategy_key: 'preset' + i, name, research_id: 'M02_RealizedCorr_Only',
        research_round: '2026-11-30-futures-review-opt', category: '相关性风险预算波段',
        direction: '多空双向（单向净仓）', cadence: '每 12 小时评估', universe: '全 19 合约分层',
        exposure: '总敞口上限 1.00×', summary: '在共同可交易的合约中按策略窗口选仓。',
      },
      rules: [
        { key: 'entry', label: '进场条件', text: '闭合窗口评分达标且未追高。' },
        { key: 'exit', label: '退出条件', text: '评分转弱或触发止损退出。' },
        { key: 'stop_loss', label: '止损条件', text: '24h-ATR 初始硬止损。' },
        { key: 'take_profit', label: '止盈与锁盈条件', text: '两档 ATR 棘轮锁盈追踪。' },
      ],
    }));
    let runtimeRequests = 0;
    let enabled = false;
    await page.route('**/api/v1/**', async route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/api/v1/auth/status') return route.fulfill({ json: {
        loggedIn: true, user: { uid: 7, username: 'Tester', role: 'admin' },
      } });
      if (url.pathname === '/api/v1/crypto/simulation/preset0/trade-alerts') {
        if (route.request().method() === 'PUT') enabled = route.request().postDataJSON().enabled;
        return route.fulfill({ json: { enabled, editable: true } });
      }
      if (url.pathname === '/api/v1/crypto/simulation') { runtimeRequests++; return route.fulfill({ json: { initial_equity: 1000, items } }); }
      if (url.pathname === '/api/v1/crypto/strategy/backtests') return route.fulfill({ json: { items: items.map(i => ({
        ...i, research: { fixed_1x_cagr_pct: 21.28, fixed_1x_max_dd_pct: 7.26, cagr_pct: 48.35, max_dd_pct: 10.57, sharpe: 2.07, calmar: 4.57, eval_minutes: 240, scope: '原生 Top-3' },
      })) } });
      return route.fulfill({ json: dashboardResponse(url) });
    });
    await page.goto('/crypto/' + view);
    const rows = page.locator('article').filter({ has: page.getByText(view === 'strategy' ? '灵活年化' : '累计年化收益率', { exact: true }) });
    await expect(rows).toHaveCount(3);
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 960 });
      await expect(rows.first().getByText(view === 'strategy' ? '+48.35%' : '+10.00%', { exact: true })).toHaveCount(view === 'strategy' ? 1 : 2);
      await expect(rows.first().getByText(view === 'strategy' ? '固定 1× 年化' : '累计盈亏', { exact: true })).toBeVisible();
      await expect(rows.first().getByText(view === 'strategy' ? '灵活最大回撤' : '运行时间', { exact: true })).toBeVisible();
      if (view === 'strategy') {
        for (const text of ['+21.28%', '固定 1× 最大回撤', '7.26%', '10.57%']) {
          await expect(rows.first().getByText(text, { exact: true })).toBeVisible();
        }
      }
      const bounds = await rows.evaluateAll(nodes => nodes.map(n => {
        const box = n.getBoundingClientRect();
        return { left: box.left, top: box.top, bottom: box.bottom, width: box.width };
      }));
      for (let i = 1; i < bounds.length; i++) {
        expect(bounds[i].top).toBeGreaterThanOrEqual(bounds[i-1].bottom);
        expect(bounds[i].left).toEqual(bounds[0].left);
        expect(bounds[i].width).toEqual(bounds[0].width);
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
      await page.screenshot({ path: testInfo.outputPath(`${view}-${width}.png`) });
    }
    if (view === 'strategy') {
      expect(runtimeRequests).toBe(0);
      await expect(rows.getByText('运行时间', { exact: true })).toHaveCount(0);
      await rows.first().getByRole('button', { name: '查看策略详情' }).click();
      const dialog = page.getByRole('dialog');
      await expect(dialog.getByRole('tab', { name: '回测表现' })).toHaveAttribute('data-state', 'active');
      await dialog.getByRole('tab', { name: '策略规则' }).click();
      await expect(dialog.getByTestId('strategy-rules-panel').getByText('闭合窗口评分达标且未追高。')).toBeVisible();
      await page.keyboard.press('Escape');
    } else {
      await rows.first().getByRole('button', { name: '查看持仓、成交与规则' }).click();
      const dialog = page.getByRole('dialog');
      await expect(dialog.getByRole('tab', { name: '概览' })).toHaveAttribute('data-state', 'active');
      await dialog.getByRole('tab', { name: '当前持仓' }).click();
      await expect(dialog.getByRole('table', { name: '当前合约持仓' })).toBeVisible();
      await dialog.getByRole('tab', { name: '最近交易' }).click();
      await expect(dialog.getByText('暂无模拟成交')).toBeVisible();
      await dialog.getByRole('tab', { name: '策略规则' }).click();
      await expect(dialog.getByTestId('strategy-rules-panel').getByText('闭合窗口评分达标且未追高。')).toBeVisible();
      await dialog.getByRole('tab', { name: '提醒设置' }).click();
      const toggle = dialog.getByRole('switch', { name: '开平仓通知' });
      await expect(toggle).not.toBeChecked();
      await toggle.click();
      await expect(toggle).toBeChecked();
      expect(enabled).toBe(true);
      await page.screenshot({ path: testInfo.outputPath('simulation-settings.png') });
    }
  });
}
