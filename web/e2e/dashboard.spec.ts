import { expect, test } from '@playwright/test';
import { dashboardResponse } from '../tests/fixtures/dashboard';

for (const width of [390, 768, 1024, 1280, 1440, 1920]) {
  for (const theme of ['light', 'dark']) {
    test(`public dashboard at ${width}px in ${theme}`, async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: 1080 });
      await page.clock.setFixedTime(new Date('2026-09-09T08:00:00Z'));
      await page.addInitScript(value => { localStorage.setItem('theme', value); localStorage.setItem('display_timezone', 'Asia/Shanghai'); }, theme);
      const unexpected: string[] = [];
      const requests: string[] = [];
      const errors: string[] = [];
      page.on('pageerror', error => errors.push(error.message));
      await page.route('**/api/v1/**', async route => {
        requests.push(route.request().url());
        try { await route.fulfill({ json: dashboardResponse(new URL(route.request().url())) }); }
        catch { unexpected.push(route.request().url()); await route.fulfill({ status: 404, json: {} }); }
      });
      await page.goto('/');
      await expect(page).toHaveURL(/\/dashboard$/);
      await expect(page.getByRole('heading', { name: '市场动态', exact: true })).toBeVisible();
      if (width >= 1024) {
        const nav = page.getByTestId('desktop-main-nav');
        await expect(nav.getByRole('link', { name: '市场动态', exact: true })).toBeVisible();
        const last = await nav.getByRole('button', { name: '任务中心' }).boundingBox();
        const market = await page.getByTestId('global-market-control').boundingBox();
        expect(last!.x + last!.width).toBeLessThan(market!.x);
      } else {
        await expect(page.getByTestId('mobile-nav-trigger')).toBeVisible();
      }
      await expect(page.getByTestId('dashboard-feed-item')).toHaveCount(8);
      await expect(page.getByTestId('dashboard-feed-item').first()).toContainText('ORCL FY27 Q1');
      const structure = page.getByRole('region', { name: 'Market Structure' });
      await expect(structure.getByText('2.8%', { exact: true })).toHaveCount(2);
      const metric = structure.locator('summary').first();
      await metric.click();
      await expect(structure.getByText(/5D 基准收益/).first()).toBeVisible();
      await metric.click();
      const regime = page.getByRole('region', { name: '市场环境', exact: true });
      for (const value of ['72.4', '53.2', '趋势 76', '宽度 71', '风险 68', '数据日期 2026-09-18']) {
        await expect(regime).toContainText(value);
      }
      const rings = regime.locator('circle[stroke-dasharray]');
      await expect(rings).toHaveCount(2);
      await expect(rings.first()).toHaveAttribute('stroke-dasharray', '72.4 100');
      await expect(rings.last()).toHaveAttribute('stroke-dasharray', '53.2 100');
      await expect(page.getByTestId('market-dashboard')).not.toContainText('最大风险敞口');
      const labels = ['Market Structure', '市场环境', '策略变化', 'Latest', "What's Next", 'Model Pulse'];
      let previousBottom = 0;
      for (const label of labels) {
        const box = await page.getByRole('region', { name: label, exact: true }).boundingBox();
        expect(box).not.toBeNull();
        // Latest and What's Next share a row.
        if (label !== "What's Next") expect(box!.y).toBeGreaterThanOrEqual(previousBottom);
        previousBottom = Math.max(previousBottom, box!.y + box!.height);
      }
      await expect(page.getByRole('region', { name: 'Model Pulse', exact: true })).toContainText('NVIDIA');
      expect(requests.some(url => url.includes('/quant/market-regime/latest'))).toBe(false);
      for (const market of ['CN', 'US']) {
        expect(requests.filter(value => {
          const url = new URL(value);
          return url.pathname === '/api/v1/trend-following/dashboard' && url.searchParams.get('market') === market;
        })).toHaveLength(1);
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      expect(unexpected).toEqual([]); expect(errors).toEqual([]);
      await page.screenshot({ path: testInfo.outputPath(`dashboard-${width}-${theme}.png`), fullPage: true });
    });
  }
}

test('login defaults to the public dashboard without requesting private market data', async ({ page }) => {
  await page.route('https://ahri.cool/**', route => route.fulfill({ contentType: 'text/html', body: '' }));
  let loggedIn = false;
  const unexpected: string[] = [];
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/v1/auth/status' && !loggedIn) return route.fulfill({ json: { loggedIn: false, user: null } });
    if (url.pathname === '/api/v1/auth/lookup') return route.fulfill({ json: { ok: true, needsPasswordSetup: false } });
    if (url.pathname === '/api/v1/auth/login') { loggedIn = true; return route.fulfill({ json: { ok: true } }); }
    try { return route.fulfill({ json: dashboardResponse(url) }); }
    catch { unexpected.push(url.pathname); return route.fulfill({ status: 404, json: {} }); }
  });
  await page.goto('/login');
  await page.getByTestId('login-email').fill('reviewer@example.com');
  await page.getByTestId('login-submit').click();
  await page.getByTestId('login-password').fill('test-password');
  await page.getByTestId('login-submit').click();
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.locator('iframe[src="https://ahri.cool/"]')).toHaveCount(0);
  await expect(page.getByRole('heading', { name: '市场动态', exact: true })).toHaveCSS('font-family', /^"?LXGW WenKai Mono/);
  await expect(page.getByTestId('dashboard-feed-item')).toHaveCount(8);
  expect(unexpected).toEqual([]);
});


test('navigation remains usable while homepage summaries are pending', async ({ page }) => {
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/v1/trend-following/dashboard') await pending;
    await route.fulfill({ json: dashboardResponse(url) });
  });
  try {
    await page.goto('/dashboard');
    await expect(page.getByRole('region', { name: '市场环境' }).getByLabel('正在加载')).toHaveCount(2);
    await page.getByTestId('desktop-main-nav').getByRole('link', { name: '时间线', exact: true }).click();
    await expect(page).toHaveURL(/\/timeline$/);
  } finally {
    release();
  }
});
