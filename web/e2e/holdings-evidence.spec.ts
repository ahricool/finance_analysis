import { expect, test } from '@playwright/test';
import { dashboardResponse } from '../tests/fixtures/dashboard';

for (const width of [1280, 1440, 1920]) {
  test(`holdings records without retired engine at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 1000 });
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(error.message));
    const requests: string[] = [];
    await page.routeWebSocket('**/api/v1/market-data/ws**', socket => {
      socket.onMessage(() => socket.send(JSON.stringify({ type: 'snapshot', quotes: [] })));
    });
    await page.route('**/api/v1/**', async route => {
      const url = new URL(route.request().url());
      const path = url.pathname;
      requests.push(path);
      if (path === '/api/v1/stocks/search') return route.fulfill({ json: { items: [] } });
      if (path === '/api/v1/market-data/opportunity-tracking') return route.fulfill({ json: { items: {
        '600519.SH': { direction: 'bullish', entry: 110, stop: 118, as_of: '2026-09-18T07:00:00Z',
          event_at: '2026-09-18T06:55:00Z', signals: [], exit: null, action: '继续跟踪' },
      } } });
      if (path === '/api/v1/holdings/summary') return route.fulfill({ json: {
        market: 'CN', accounts: [{ id: 1, name: 'A股账户', market: 'CN', cash: '90000', currency: 'CNY' }], cash: '90000', market_value: '12000', total_asset: '102000', gross_exposure: '0.1176',
        positions: [{ id: 11, account_id: 1, market: 'CN', symbol: '600519.SH', name: '贵州茅台', asset_type: 'STOCK', quantity: '100', average_cost: '100', current_price: '120', market_value: '12000', weight: '0.1176', unrealized_pnl: '2000' }],
      } });
      if (path.endsWith('/operations')) return route.fulfill({ json: { items: [{ executed_at: '2026-09-18T07:00:00Z', side: 'SELL', quantity: '20', price: '121' }] } });
      if (path.endsWith('/markers')) return route.fulfill({ json: { items: [] } });
      if (path === '/api/v1/trend-following/600519.SH') return route.fulfill({ json: { latest: { code: '600519.SH', trade_date: '2026-09-21', state: 'TRENDING', rank: 5, alpha_score: 81, reasons: ['趋势保持向上'] } } });
      if (path === '/api/v1/quant/signals/600519.SH') return route.fulfill({ json: { trade_date: '2026-09-18', signal: 'WATCH', final_score: 72, model_version: 'v2', reasons: ['量化信号独立观察'] } });
      if (path.includes('/etf-rotation/600519')) return route.fulfill({ status: 404, json: { detail: 'not covered' } });
      if (path.endsWith('/600519.SH/context')) return route.fulfill({ json: [{ industry_code: '881101.TI', industry_name: '食品饮料', trade_date: '2026-09-21', state: 'STRONG', strength_score: 80, strength_rank: 2, members_observed_at: '2026-09-21T10:00:00Z' }] });
      if (path.endsWith('/quote')) return route.fulfill({ status: 404, json: { detail: 'No quote' } });
      if (path.endsWith('/classification')) return route.fulfill({ json: { code: '600519.SH', memberships: { indices: [], industries: [] } } });
      if (path.includes('/daily-bars/')) return route.fulfill({ json: { symbol: '600519.SH', bars: [], warnings: [] } });
      return route.fulfill({ json: dashboardResponse(url) });
    });
    await page.goto('/market/holdings');
    await expect(page.getByTestId('cash')).toContainText('90,000');
    await expect(page.getByText('参考 110 · 保护 118')).toBeVisible();
    await expect(page.getByText(/等待新分钟线 · 上次评估/)).toContainText('2026/09/18 15:00');
    expect(requests.filter(path => path === '/api/v1/holdings/summary')).toHaveLength(1);
    await page.getByRole('button', { name: '600519.SH - 贵州茅台', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('tab', { name: '持仓', exact: true }).click();
    await expect(dialog.getByRole('tab', { name: '研究概览', exact: true })).toHaveCount(0);
    await expect(dialog).toContainText('2026/09/18 15:00 SELL 20 @121');
    await expect(dialog.getByText('交易提醒', { exact: true })).toHaveCount(0);
    expect(requests.filter(path => path.startsWith('/api/v1/trade-engine/'))).toHaveLength(0);
    expect(requests.filter(path => path.startsWith('/api/v1/trend-following/'))).toHaveLength(0);
    expect(requests.filter(path => path.startsWith('/api/v1/quant/'))).toHaveLength(0);
    expect(requests.filter(path => path.endsWith('/600519.SH/context'))).toHaveLength(0);
    await page.screenshot({ path: testInfo.outputPath(`holdings-records-${width}.png`), fullPage: true });
    await dialog.getByRole('tab', { name: '行业', exact: true }).click();
    await expect(dialog.getByTestId('industry-detail-panel')).toContainText('食品饮料');
    await expect(dialog.getByTestId('industry-detail-panel').getByRole('link')).toHaveAttribute('href', /industry=881101.TI.*tradeDate=2026-09-21/);
    const box = await dialog.boundingBox();
    expect(box!.width).toBeLessThan(width);
    expect(box!.width).toBeGreaterThan(800);
    expect(Math.abs(box!.x + box!.width / 2 - width / 2)).toBeLessThan(2);
    await page.screenshot({ path: testInfo.outputPath(`holdings-evidence-${width}.png`), fullPage: true });
    expect(errors).toEqual([]);
  });
}
