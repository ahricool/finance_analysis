import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';

for (const width of [390, 1440]) {
  test(`factor research at ${width}px`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 1000 });
    const errors: string[] = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('**/api/v1/**', route => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith('/auth/status')) return route.fulfill({ json: {
        loggedIn: true, user: { uid: 1, username: 'Tester', role: 'user', extra: {} },
      } });
      if (url.pathname.endsWith('/factors')) {
        const market = url.searchParams.get('market') === 'US' ? 'US' : 'CN';
        const record = JSON.parse(readFileSync(`../src/finance_analysis/factors/round_${market}.json`, 'utf8'));
        return route.fulfill({ json: { catalog: record.catalog, record, history: [record], more: false } });
      }
      return route.fulfill({ json: {} });
    });
    await page.goto('/strategies/factors?market=CN');
    await expect(page.getByRole('heading', { name: '因子库' })).toBeVisible();
    await expect(page.locator('article canvas')).toHaveCount(3);
    await expect(page.getByRole('combobox', { name: '历史研究记录' })).toBeVisible();
    const head = page.locator('th').last();
    await expect(head).toHaveAttribute('aria-sort', 'descending');
    await head.locator('button').first().click();
    await expect(head).toHaveAttribute('aria-sort', 'ascending');
    await expect(page.locator('tbody tr').last()).toContainText('—');
    await page.getByLabel('搜索因子').fill('downside');
    await expect(page.locator('tbody tr')).toHaveCount(1);
    await expect(page.locator('article')).toContainText('下行韧性');
    for (const canvas of await page.locator('article canvas').all()) {
      await expect.poll(() => canvas.evaluate(element => {
        const c = element as HTMLCanvasElement;
        return c.getContext('2d')!.getImageData(0, 0, c.width, c.height).data.some(v => v !== 0);
      })).toBe(true);
    }
    await page.screenshot({ path: info.outputPath('library.png'), fullPage: true });
    await page.getByRole('tab', { name: '组合研究' }).click();
    await expect(page.locator('figure canvas')).toBeVisible();
    await expect(page.getByText('全部 15 对试验')).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.getByTestId('global-market-switch').click();
    await expect(page.getByText(/美股 · 475/)).toBeVisible();
    await page.getByRole('tab', { name: '研究记录' }).click();
    await expect(page.getByText(/输入 SHA256/)).toBeVisible();
    expect(errors).toEqual([]);
  });
}
