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

function rotation(market: string, empty = false) {
  const f = fixture(market);
  const sessions = f.points.map((p) => p.day);
  const all = <T>(v: T) => sessions.map(() => v);
  const numeric = (v: number) => all(empty ? null : v);
  const benchmark = { code: market === 'CN' ? '510300.SH' : 'SPY.US', name: '基准' };
  const assets = f.legs.map((leg, k) => ({
    leg,
    category: 'equity',
    x: numeric(102 + k),
    y: numeric(103),
    dx: numeric(1),
    dy: numeric(2),
    previous: all('improving'),
    zone: sessions.map((_, i) => (empty ? null : !k && i === 28 ? 'leading' : 'improving')),
    duration: numeric(1),
    own: numeric(0.05),
    excess: numeric(0.03),
    reason: all(empty ? 'both' : null),
    last_valid: all(null),
  }));
  return {
    meta: { benchmark, market, offset: 1, window: '1y', target: sessions.at(-1) },
    sessions,
    assets,
    pairs: [{ pair_key: f.key, name: f.config.name, signals: f.config.signals }],
    components: [
      {
        pair_key: f.key,
        direction: 1,
        weight: 1,
        change20: numeric(0.02),
        change60: numeric(0.06),
        effective: numeric(1),
        score: numeric(65),
        contribution: numeric(15),
        delta5: numeric(-2),
        weight_delta: numeric(0),
        reason: all(empty ? 'gap' : null),
      },
    ],
    risk: {
      score: numeric(65),
      state: all(empty ? null : 'attack'),
      reason: all(empty ? 'coverage' : null),
      coverage: all(empty ? 0 : 1),
      count: all(empty ? 0 : 1),
      delta1: numeric(1),
      delta5: numeric(-2),
      delta20: numeric(0),
      changed1: all(false),
      changed5: all(false),
      changed20: all(false),
      benchmark20: numeric(0.02),
      benchmark_index: numeric(100),
    },
  };
}
test('rotation deep link, local playback, same-day detail and return', async ({ page }) => {
  const reads = await prepare(page);
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.route('**/style-ratios/rotation?*', (r) => {
    reads.push(r.request().url());
    return r.fulfill({ json: rotation('CN') });
  });
  await page.goto(
    '/market/style-ratios?market=CN&view=rotation&pair=cn_star_chinext_div&rule=trend&range=1y&start=2025-01-10&as_of=2025-01-30&tail=10',
  );
  const day = page.getByTestId('rotation-day');
  await expect(day).toContainText('2025-01-30');
  await expect(page.getByText('无新增')).toBeVisible();
  await expect(page.getByText('新建组合')).toHaveCount(0);
  await page.getByText('初始化 / 补数').click();
  await expect(page.getByText('整个市场', { exact: true })).toBeVisible();
  await expect(page.getByText('当前组合', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: '上一交易日' }).click();
  await expect(page).toHaveURL(/play_day=2025-01-29/);
  await page.getByRole('button', { name: /588300.SH.*改善→领先/ }).click();
  await page.getByRole('button', { name: '适配坐标' }).click();
  await page.getByRole('button', { name: '20 日', exact: true }).click();
  await page.getByRole('button', { name: '近 5 日推动' }).click();
  await page.getByRole('button', { name: /双创组合.*-2.0/ }).click();
  const table = page.getByRole('table', { name: '评分拆解' });
  await table.getByRole('button', { name: /5 日贡献变化/ }).click();
  expect(reads).toHaveLength(1);
  expect(reads[0]).toContain('/rotation?market=CN&as_of=2025-01-30&window=1y');
  await table.getByRole('button', { name: /双创组合/ }).click();
  await expect(page.locator('[data-ratio-chart]')).toBeVisible();
  await expect(page).toHaveURL(/as_of=2025-01-29/);
  await expect(page).not.toHaveURL(/rule=|start=|focus=|view=rotation/);
  await page.goBack();
  await expect(day).toContainText('2025-01-29');
  await expect(page).toHaveURL(/focus=588300.SH/);
  await expect(table).toBeVisible();
  await expect(table.locator('tbody tr').first()).toHaveClass(/text-brand/);
  await expect(page).toHaveURL(/rule=trend/);
  const count = reads.length;
  const plot = page.getByTestId('risk-history');
  await plot.hover({ position: { x: 90, y: 90 } });
  await expect(page.getByTestId('risk-preview')).toContainText('预览');
  await plot.click({ position: { x: 90, y: 90 } });
  await expect(day).not.toContainText('2025-01-29');
  const locked = page.url();
  await page.getByRole('button', { name: '播放', exact: true }).click();
  await page.waitForTimeout(950);
  expect(page.url()).toBe(locked);
  await page.getByRole('button', { name: '暂停', exact: true }).click();
  await expect(page).not.toHaveURL(locked);
  await page.getByRole('button', { name: '播放', exact: true }).click();
  await page.getByRole('button', { name: '暂停', exact: true }).click();
  await page.getByRole('button', { name: '已选', exact: true }).click();
  await page.getByRole('button', { name: /隐藏 588300/ }).click();
  await expect(page.getByText('暂无选中标的')).toBeVisible();
  await page.getByRole('button', { name: '重置', exact: true }).click();
  expect(reads).toHaveLength(count);
  await page.getByText('比值研究', { exact: true }).click();
  await expect(page.locator('[data-ratio-chart]')).toBeVisible();
  await expect(page).toHaveURL(/range=1y.*start=2025-01-10/);
  expect(errors).toEqual([]);
});

test('mobile rotation drops late market responses and handles empty data', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  const reads = await prepare(page);
  const requests: string[] = [];
  await page.route('**/style-ratios/rotation?*', async (r) => {
    const m = new URL(r.request().url()).searchParams.get('market')!;
    requests.push(m);
    if (m === 'US') await new Promise((resolve) => setTimeout(resolve, 550));
    return r.fulfill({ json: rotation(m, m === 'CN') });
  });
  await page.goto(
    '/market/style-ratios?view=rotation&market=US&focus=QQQ.US&play_day=2025-01-29&as_of=2025-01-30&tail=5',
  );
  await expect.poll(() => requests.length).toBe(1);
  await page.getByTestId('global-market-switch').click();
  await expect(page.getByText('暂无综合分')).toBeVisible();
  await expect(page).not.toHaveURL(/as_of|play_day|focus|tail=/);
  await page.waitForTimeout(650);
  await expect(page.getByTestId('rotation-day')).toContainText('CN');
  await expect(page.getByText('当日无完整点', { exact: false })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.goBack();
  await expect(page.getByTestId('rotation-day')).toContainText('US · 回看 2025-01-29');
  await expect(page.getByText(/美股组合 · 分子/)).toBeVisible();
  expect(requests).toEqual(['US', 'CN', 'US']);
  expect(reads).toEqual([]);
});

test('selecting a driver or ETF during playback pins the visible session', async ({ page }) => {
  const reads = await prepare(page);
  await page.route('**/style-ratios/rotation?*', (route) => {
    reads.push(route.request().url());
    return route.fulfill({ json: rotation('CN') });
  });
  await page.goto('/market/style-ratios?view=rotation&market=CN&play_day=2025-01-05');
  const day = page.getByTestId('rotation-day');
  const play = page.getByRole('button', { name: '播放', exact: true });
  await expect(day).toContainText('2025-01-05');
  await play.click();
  await expect(day).not.toContainText('2025-01-05');
  await page.getByRole('button', { name: /双创组合.*15\.0/ }).click();
  await expect(play).toBeVisible({ timeout: 1500 });
  const locked = (await day.innerText()).slice(-10);
  await expect(page).toHaveURL(new RegExp('play_day=' + locked));
  await page.waitForTimeout(900);
  await expect(day).toContainText(locked);
  await play.click();
  await expect(day).not.toContainText(locked);
  await page.getByRole('button', { name: /1 588300.SH.*改善/ }).click();
  await expect(play).toBeVisible();
  const selected = (await day.innerText()).slice(-10);
  await expect(page).toHaveURL(new RegExp('play_day=' + selected));
  expect(reads).toHaveLength(1);
  await page.getByRole('button', { name: /双创组合 · 分子/ }).click();
  await expect(page).toHaveURL(new RegExp('as_of=' + selected));
  await page.goBack();
  await expect(day).toContainText(selected);
});
