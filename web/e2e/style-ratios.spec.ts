import { test, expect, type Page } from '@playwright/test';

function fixture(market: string, key?: string) {
  const us = market === 'US';
  const legs = (us ? ['QQQ.US', 'SCHD.US'] : ['588300.SH', '515080.SH']).map((code, i) => ({
    code,
    name: '离线 ETF ' + i,
    style_name: (us ? ['纳指100', '美国股息股'] : ['双创50', '中证红利'])[i],
    source: 'offline',
    first: '2025-01-01',
    last: '2025-01-30',
    gaps: 0,
  }));
  const points = Array.from({ length: 30 }, (_, i) => ({
    day: '2025-01-' + String(i + 1).padStart(2, '0'),
    a: 1 + i / 30,
    b: 1,
    ratio: 1 + i / 30,
    norm_a: 100 + i,
    norm_b: 100,
    upper: 1.5,
    lower: 1.1,
    stage: '观察',
    direction: 'B',
    progress: 0,
    weights: [0.5, 0.5, 0],
  }));
  return {
    key: key || (us ? 'us_qqq_schd' : 'cn_star_chinext_div'),
    config: {
      market,
      name: key ? '副本' : us ? '美股组合' : '双创组合',
      category: '风格',
      signals: legs.map((l) => l.code),
      rule: 'trend',
      rules: ['trend', 'reverse'],
      confirm: 5,
    },
    rule: 'trend',
    target: '2025-01-30',
    actual: '2025-01-30',
    current: points[29],
    points,
    legs,
    periods: [
      {
        side: 'equal',
        start: points[0].day,
        end: points[19].day,
        days: 19,
        ongoing: false,
        gap: false,
        total: 0.12,
        opposite: null,
        excess: null,
        drawdown: 0,
      },
      {
        side: 'B',
        start: points[19].day,
        end: points[29].day,
        days: 10,
        ongoing: true,
        gap: false,
        total: -0.001,
        opposite: 0.2,
        excess: -0.201,
        drawdown: -0.001,
      },
    ],
    events: [
      {
        day: points[18].day,
        planned: points[19].day,
        executed: points[19].day,
        action: 'B',
        ratio: 1.6,
        status: '已模拟',
        reason: '连续 5 日高于上轨',
        lower: 1.1,
        upper: 1.5,
        outcomes: [{ horizon: 20, status: '未到期' }],
      },
    ],
    stats: { cycles: 0, buys: 0 },
    groups: [],
    spark: [1, 1.2, null, 1.4],
    version: '1',
    private: !!key,
  };
}
async function prepare(page: Page) {
  const reads: string[] = [];
  let saved = false;
  await page.route('**/api/v1/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path.endsWith('/auth/status'))
      return route.fulfill({ json: { loggedIn: true, user: { uid: 1, username: 'Tester', role: 'admin' } } });
    if (!path.includes('style-ratios')) return route.fulfill({ json: {} });
    reads.push(path + url.search);
    if (path.endsWith('/overview')) {
      const m = url.searchParams.get('market') || 'CN';
      const f = fixture(m);
      return route.fulfill({ json: { target: f.target, items: saved ? [f, fixture(m, 'cn_copy')] : [f] } });
    }
    if (path.endsWith('/pairs')) {
      saved = true;
      return route.fulfill({ status: 202, json: { key: 'cn_copy', task_id: 'offline' } });
    }
    if (route.request().method() === 'DELETE') {
      saved = false;
      return route.fulfill({ status: 204 });
    }
    const f = fixture(path.includes('us_') ? 'US' : 'CN', path.endsWith('cn_copy') ? 'cn_copy' : undefined);
    if (url.searchParams.get('rule') === 'reverse') {
      f.rule = 'reverse';
      await new Promise((resolve) => setTimeout(resolve, 300));
    }
    return route.fulfill({ json: f });
  });
  return reads;
}
test('deep links, stale requests, range, markers, export and market history', async ({ page }) => {
  const reads = await prepare(page);
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.goto('/market/style-ratios?market=CN&pair=cn_star_chinext_div&rule=trend&range=5y');
  await expect(page.locator('canvas').first()).toBeVisible();
  await expect(page.getByRole('heading', { name: '双创组合' })).toBeVisible();
  await page.getByRole('button', { name: '1年', exact: true }).click();
  await expect(page).toHaveURL(/range=1y/);
  await page.getByRole('button', { name: '2025-01-19', exact: true }).click();
  expect(reads).toHaveLength(2);
  const download = page.waitForEvent('download');
  await page.getByText('导出全部').click();
  expect((await download).suggestedFilename()).toMatch(/xlsx$/);
  await page.getByLabel('选择规则').click();
  await page.getByRole('option', { name: '分位逆向' }).click();
  await page.getByTestId('global-market-switch').click();
  await expect(page.getByRole('heading', { name: '美股组合' })).toBeVisible();
  await expect(page).not.toHaveURL(/pair=|rule=/);
  await page.waitForTimeout(400);
  await expect(page.getByRole('heading', { name: '双创组合' })).toHaveCount(0);
  await page.goBack();
  await expect(page.getByRole('heading', { name: '双创组合' })).toBeVisible();
  expect(errors).toEqual([]);
});
test('copies, reverses, clears thresholds and deletes private pair', async ({ page }) => {
  await prepare(page);
  await page.goto('/market/style-ratios?market=CN');
  await page.getByText('复制并设线').click();
  await page.getByLabel('下限', { exact: true }).fill('0.8');
  await page.getByText('交换分子与分母').click();
  await expect(page.getByLabel('下限', { exact: true })).toHaveValue('');
  await page.getByRole('button', { name: '保存', exact: true }).click();
  await expect(page.getByRole('heading', { name: '副本' })).toBeVisible();
  await page.getByRole('button', { name: '删除', exact: true }).click();
  await page.getByRole('button', { name: '确定', exact: true }).click();
  await expect(page.getByRole('heading', { name: '双创组合' })).toBeVisible();
});
test('empty history keeps setup and retry accessible', async ({ page }) => {
  await prepare(page);
  await page.route('**/style-ratios/pairs/cn_star_chinext_div*', (route) =>
    route.fulfill({
      json: { ...fixture('CN'), issue: '缺少有效日线', points: [], events: [], periods: [], current: null },
    }),
  );
  await page.goto('/market/style-ratios');
  await expect(page.getByText('尚无共同有效日线')).toBeVisible();
  await expect(page.getByText('初始化 / 补数')).toBeVisible();
  await expect(page.getByText('刷新', { exact: true })).toBeEnabled();
});
test('names switch with the rule, holding intervals sort and restore zoom locally', async ({ page }) => {
  const reads = await prepare(page);
  await page.goto('/market/style-ratios?market=CN&rule=reverse&range=5y');
  await expect(page.getByText(/低于P20转入双创50，高于P80转入中证红利/)).toBeVisible();
  await expect(page.locator('body')).not.toContainText(/转入\s*[AB]\b/);
  const chart = page.locator('[data-ratio-chart]');
  await expect(chart.getByLabel('模拟成交点')).not.toBeChecked();
  await chart.getByLabel('模拟成交点').check();
  await expect(chart.getByLabel('持仓底色')).toBeChecked();
  await page.getByRole('button', { name: '轮动明细' }).click();
  const table = page.getByRole('table', { name: '轮动明细' });
  for (let i = 0; i < 2; i++) {
    await table.getByRole('button', { name: /对侧收益/ }).click();
    await expect(table.locator('tbody tr').last()).toContainText('初始各半');
  }
  await table.getByRole('button', { name: /定位中证红利/ }).click();
  await expect(chart).toContainText('持仓区间 2025-01-20 至 2025-01-30');
  await chart.getByLabel('持仓底色').uncheck();
  await expect(chart.getByRole('button', { name: '5年' })).toHaveAttribute('aria-pressed', 'false');
  await chart.getByText('恢复区间').click();
  await expect(chart.getByRole('button', { name: '5年' })).toHaveAttribute('aria-pressed', 'true');
  const download = page.waitForEvent('download');
  await page.getByText('导出全部').click();
  expect((await download).suggestedFilename()).toContain('轮动明细');
  expect(reads).toHaveLength(2);
});
