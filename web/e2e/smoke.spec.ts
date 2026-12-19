import { expect, test, type Page } from '@playwright/test';

const smokePassword = process.env.FA_WEB_SMOKE_PASSWORD;

const smokeEmail = process.env.FA_WEB_SMOKE_EMAIL ?? 'whoreahri@gmail.com';

async function login(page: Page) {
  test.skip(!smokePassword, 'Set FA_WEB_SMOKE_PASSWORD to run authenticated smoke tests.');

  await page.goto('/login');
  await page.waitForLoadState('domcontentloaded');

  const dashboardLink = page.getByRole('link', { name: '市场动态' });

  const isAlreadyAuthenticated =
    page.url().endsWith('/dashboard') ||
    (await dashboardLink.isVisible({ timeout: 2_000 }).catch(() => false));

  if (isAlreadyAuthenticated) {
    await page.waitForLoadState('domcontentloaded');
    return;
  }

  const emailInput = page.getByTestId('login-email');
  await expect(emailInput).toBeVisible({ timeout: 10_000 });
  await emailInput.fill(smokeEmail);

  await Promise.all([
    page.waitForResponse(
      (response) => response.url().includes('/api/v1/auth/lookup') && response.status() === 200,
      { timeout: 15_000 },
    ),
    page.getByTestId('login-submit').click(),
  ]);

  const passwordInput = page.getByTestId('login-password');
  await expect(passwordInput).toBeVisible({ timeout: 10_000 });
  await passwordInput.fill(smokePassword!);

  await Promise.all([
    page.waitForResponse(
      (response) => response.url().includes('/api/v1/auth/login') && response.status() === 200,
      { timeout: 15_000 },
    ),
    page.getByTestId('login-submit').click(),
  ]);

  await page.waitForURL('**/dashboard', { timeout: 15_000 });
  await page.waitForLoadState('domcontentloaded');
  await page.waitForTimeout(1000);
}

async function mockAuthenticatedSession(page: Page) {
  await page.route('**/api/v1/**', async (route) => {
    const url = new URL(route.request().url());
    let body: object = {};

    if (url.pathname === '/api/v1/auth/status') {
      body = {
        loggedIn: true,
        user: {
          uid: 1,
          username: 'Desktop Tester',
          email: 'desktop@example.com',
          avatarUrl: null,
          role: 'user',
          extra: { gender: 'unknown' },
        },
      };
    } else if (url.pathname === '/api/v1/timeline/summary') {
      body = [];
    } else if (url.pathname === '/api/v1/timeline') {
      body = {
        date: url.searchParams.get('date'),
        items: [],
        total: 0,
        next_cursor: null,
        has_more: false,
        limit: 20,
      };
    } else if (url.pathname === '/api/v1/watch-list') {
      body = { items: [], total: 0 };
    } else if (url.pathname === '/api/v1/watch-list/tags') {
      body = [];
    }

    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body),
    });
  });
}

test.describe('web smoke', () => {
  test.beforeEach(async ({ page }) => {
    // The decorative site must not be a dependency of sign-in.
    await page.route('https://ahri.cool/**', route => route.abort());
  });

  test('module sidebar reveals labels without shifting centered content and follows scrolling', async ({ page }) => {
    await mockAuthenticatedSession(page);
    await page.routeWebSocket('**/api/v1/market-data/ws**', () => {});
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/market/watch-list');

    const sidebar = page.getByRole('navigation', { name: '市场页面导航' });
    const activeLink = sidebar.getByRole('link', { name: '自选股' });
    const label = activeLink.getByText('自选股');
    const content = page.getByTestId('module-content');
    await expect(activeLink).toHaveAttribute('aria-current', 'page');
    await content.evaluate(el => { el.style.minHeight = '1600px'; });
    await expect(label).toBeHidden();

    const viewportWidth = await page.evaluate(() => document.documentElement.clientWidth);
    const initialContent = (await content.boundingBox())!;
    const initialSidebar = (await sidebar.boundingBox())!;
    expect(initialContent.x).toBeCloseTo((viewportWidth - initialContent.width) / 2, 0);
    expect(initialSidebar.x + initialSidebar.width).toBeLessThan(initialContent.x);

    await sidebar.hover();
    await expect(label).toBeVisible();
    await expect.poll(async () => (await sidebar.boundingBox())!.width).toBeGreaterThan(initialSidebar.width);
    expect(await content.boundingBox()).toEqual(initialContent);

    await page.mouse.move(800, 150);
    await expect(label).toBeHidden();
    await expect.poll(async () => (await sidebar.boundingBox())!.width).toBe(initialSidebar.width);
    await page.keyboard.press('Tab');
    await activeLink.focus();
    await expect(label).toBeVisible();
    await activeLink.blur();
    await expect(label).toBeHidden();

    await page.mouse.wheel(0, 430);
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(400);
    const scrolledSidebar = (await sidebar.boundingBox())!;
    const scrolledContent = (await content.boundingBox())!;
    expect(scrolledSidebar.x).toBe(initialSidebar.x);
    expect(scrolledSidebar.y).toBeGreaterThan(56);
    expect(scrolledSidebar.y).toBeLessThanOrEqual(initialSidebar.y);
    expect(scrolledContent.y).toBeLessThan(0);
  });

  test('profile subpages remain reachable through the mobile drawer', async ({ page }) => {
    await mockAuthenticatedSession(page);
    await page.route('**/api/v1/auth/profile', route => route.fulfill({ json: {
      uid: 1, username: 'Mobile Tester', email: 'mobile@example.test', role: 'user', avatarUrl: null,
      extra: { gender: 'unknown' },
    } }));
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('/profile/info');
    const sidebar = page.locator('nav[aria-label="个人中心设置导航"]');
    await expect(sidebar).toHaveCount(1);
    await expect(sidebar).toBeHidden();

    const logo = page.getByTestId('mobile-nav-trigger');
    const drawer = page.getByTestId('mobile-main-nav');
    await logo.click();
    await expect(drawer.getByRole('link', { name: '我的信息' })).toHaveAttribute('aria-current', 'page');
    await drawer.getByRole('link', { name: '更改密码' }).click();
    await expect(page).toHaveURL(/\/profile\/password$/);
    await expect(logo).toHaveAttribute('aria-expanded', 'false');
    await logo.click();
    await drawer.getByRole('link', { name: '消息通知' }).click();
    await expect(page).toHaveURL(/\/profile\/notification$/);
  });

  for (const width of [390, 768, 1024, 1280, 1440, 1920]) {
    test(`primary navigation preserves its hierarchy at ${width}px`, async ({ page }) => {
      await mockAuthenticatedSession(page);
      await page.setViewportSize({ width, height: 844 });
      await page.addInitScript(theme => localStorage.setItem('theme', theme), width === 768 ? 'dark' : 'light');
      await page.goto('/timeline');
      const header = page.getByTestId('shell-header-content');
      await expect(header).toHaveCSS('color', width === 768 ? 'rgb(250, 250, 250)' : 'rgb(10, 10, 10)');
      const logo = page.getByTestId('mobile-nav-trigger');
      const desktopNav = page.getByTestId('desktop-main-nav');
      if (width >= 1024) {
        await expect(logo).toBeHidden();
        await expect(desktopNav.getByRole('link', { name: '时间线' })).toHaveAttribute('aria-current', 'page');
        await expect(desktopNav.getByRole('button', { name: '市场', exact: true })).toBeVisible();
        await desktopNav.getByRole('button', { name: '策略', exact: true }).click();
        await expect(page.getByRole('menuitem', { name: '策略模拟' })).toHaveAttribute('href', '/strategies');
        return;
      }

      await expect(desktopNav).toBeHidden();
      await logo.click();
      const drawer = page.getByTestId('mobile-main-nav');
      const marketGroup = drawer.getByRole('list', { name: '市场', exact: true });
      const researchGroup = drawer.getByRole('list', { name: '研究', exact: true });
      const timeline = drawer.getByRole('link', { name: '时间线', exact: true });
      const strategies = drawer.getByRole('list', { name: '策略', exact: true });
      await expect(timeline).toHaveAttribute('aria-current', 'page');
      await expect(marketGroup.getByRole('link', { name: '时间线' })).toHaveCount(0);
      await expect(researchGroup.getByRole('link', { name: '策略' })).toHaveCount(0);
      const heatmap = marketGroup.getByRole('link', { name: '热力图' });
      await expect(heatmap).toBeVisible();
      await expect(researchGroup).toBeVisible();
      await expect(strategies.getByRole('link', { name: '策略模拟' })).toHaveAttribute('href', '/strategies');
      // Measure in one browser frame so the drawer's opening animation cannot skew the comparison.
      const { marketBox, timelineBox, researchBox, strategiesBox } = await drawer.evaluate(nav => {
        const box = (selector: string) => {
          const { x, y, height } = nav.querySelector(selector)!.getBoundingClientRect();
          return { x, y, height };
        };
        return {
          marketBox: box('a[href="/market/heatmap"]'),
          timelineBox: box('a[href="/timeline"]'),
          researchBox: box('[aria-labelledby="mobile-nav-research"]'),
          strategiesBox: box('#mobile-nav-strategies'),
        };
      });
      expect(marketBox.x).toBeGreaterThan(timelineBox.x);
      expect(timelineBox.y).toBeGreaterThan(marketBox.y + marketBox.height);
      expect(researchBox.y).toBeGreaterThan(timelineBox.y + timelineBox.height);
      expect(strategiesBox.x).toBe(timelineBox.x);
      expect(strategiesBox.y).toBeGreaterThan(researchBox.y + researchBox.height);
      await expect(timeline.locator('..')).toHaveCSS('border-top-width', '1px');
      await expect(strategies.locator('..')).toHaveCSS('border-top-width', '1px');
      await expect(drawer.getByRole('link', { name: '定时任务' })).toHaveCount(0);
      await expect(drawer.getByRole('link', { name: 'Paper Trade' })).toHaveCount(0);
      await heatmap.click();
      await expect(page).toHaveURL(/\/market\/heatmap$/);
      await expect(logo).toHaveAttribute('aria-expanded', 'false');
      await logo.click();
      await expect(heatmap).toHaveAttribute('aria-current', 'page');
      await timeline.click();
      await expect(page).toHaveURL(/\/timeline$/);
    });
  }

  test('root keeps a stable vertical scrollbar gutter during route changes', async ({ page }) => {
    await mockAuthenticatedSession(page);
    await page.goto('/timeline');

    await expect(page.locator('html')).toHaveCSS('scrollbar-gutter', 'stable');
  });

  test('header dropdown menus do not shift the page while opening', async ({ page }) => {
    await mockAuthenticatedSession(page);
    await page.setViewportSize({ width: 1440, height: 800 });
    await page.goto('/timeline');

    const headerContent = page.getByTestId('shell-header-content');
    const initialBox = await headerContent.boundingBox();
    expect(initialBox).not.toBeNull();
    const dropdownItems: Record<string, string[]> = {
      '市场': ['自选股', '投资组合'],
      '研究': ['量化研究', 'ETF 动量轮动', '趋势跟踪'],
    };

    for (const label of ['市场', '研究', '打开用户菜单']) {
      await page.getByRole('button', { name: label, exact: true }).click();
      const menu = page.getByRole('menu');
      await expect(menu).toBeVisible();
      for (const itemLabel of dropdownItems[label] ?? []) {
        await expect(menu.getByRole('menuitem', { name: itemLabel })).toBeVisible();
      }

      expect(await headerContent.boundingBox()).toEqual(initialBox);
      expect(
        await page.evaluate(() => ({
          overflow: document.body.style.overflow,
          paddingRight: document.body.style.paddingRight,
        })),
      ).toEqual({ overflow: '', paddingRight: '' });

      await page.keyboard.press('Escape');
      await expect(page.getByRole('menu')).toBeHidden();
    }
  });

  test('login page renders the email step', async ({ page }) => {
    await page.route('**/api/v1/auth/status', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ loggedIn: false, user: null }),
      }),
    );
    await page.goto('/login');
    await page.waitForLoadState('domcontentloaded');

    await expect(page.getByText('Finance Analysis')).toBeVisible();
    const garden = page.locator('iframe[src="https://ahri.cool/"]');
    await expect(garden).toHaveAttribute('referrerpolicy', 'no-referrer');
    await expect(garden).toHaveAttribute('sandbox', 'allow-scripts allow-same-origin');
    await expect(garden).toHaveAttribute('tabindex', '-1');
    await expect(garden).toHaveCSS('pointer-events', 'none');
    await expect(page.getByTestId('login-email')).toBeVisible();
    await expect(page.getByTestId('login-password')).toHaveCount(0);
    const submitButton = page.getByRole('button', { name: '继续' });
    await expect(submitButton).toBeVisible();

    const emailBox = await page.getByTestId('login-email').boundingBox();
    const submitBox = await submitButton.boundingBox();
    expect(emailBox).not.toBeNull();
    expect(submitBox).not.toBeNull();
    expect(submitBox!.y - (emailBox!.y + emailBox!.height)).toBeGreaterThanOrEqual(20);
  });

  test('mobile password setup works while the garden is still loading', async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    await page.route('https://ahri.cool/**', async route => {
      await pending;
      await route.abort();
    });
    await page.route('**/api/v1/auth/status', route => route.fulfill({ json: { loggedIn: false, user: null } }));
    await page.route('**/api/v1/auth/lookup', route => route.fulfill({ json: { ok: true, needsPasswordSetup: true } }));
    await page.route('**/api/v1/auth/login', route => route.fulfill({ json: { ok: true, requiresRelogin: true } }));
    try {
      const garden = page.waitForRequest('https://ahri.cool/');
      await page.goto('/login', { waitUntil: 'domcontentloaded' });
      await garden;
      await page.waitForLoadState('load', { timeout: 5_000 });
      await page.getByTestId('login-email').fill('long-address-for-a-narrow-viewport@example.com');
      await page.getByTestId('login-submit').click();
      await page.getByTestId('login-password').fill('test-password');
      await page.getByTestId('login-password-confirm').fill('test-password');
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      await page.getByTestId('login-submit').click();
      await expect(page.getByRole('alert')).toContainText('设置成功');
      await expect(page.getByTestId('login-email')).toBeVisible();
    } finally {
      release();
    }
  });

  test('mobile sign-in loads only the basic WenKai shard and requests other glyphs on demand', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.route('**/api/v1/auth/status', route => route.fulfill({ json: { loggedIn: false, user: null } }));
    await page.goto('/login');
    const email = page.getByTestId('login-email');
    await expect(email).toHaveCSS('font-family', /^"?LXGW WenKai Mono/);
    await expect(page.getByTestId('login-submit')).toBeInViewport();
    await page.keyboard.press('Tab');
    await expect(email).toBeFocused();

    const downloads = () => page.evaluate(async () => {
      await document.fonts.ready;
      return performance.getEntriesByType('resource')
        .filter(entry => entry.name.endsWith('.woff2'))
        .map(entry => ({ path: new URL(entry.name).pathname, bytes: (entry as PerformanceResourceTiming).encodedBodySize }));
    });
    const initial = await downloads();
    expect(initial).toHaveLength(1);
    expect(initial[0].path).toContain('lxgw-wenkai-mono-basic');
    expect(initial[0].bytes).toBeGreaterThan(0);
    expect(initial[0].bytes).toBeLessThan(130_000);
    await email.fill('市场动态');
    await expect.poll(async () => (await downloads()).map(file => file.path)).toEqual([
      initial[0].path, expect.stringContaining('lxgw-wenkai-mono-common'),
    ]);
    await email.fill('\u{30EDE}');
    await expect.poll(async () => (await downloads()).map(file => file.path)).toEqual([
      initial[0].path, expect.stringContaining('lxgw-wenkai-mono-common'), expect.stringMatching(/lxgw-wenkai-mono-u[0-9a-f]+/),
    ]);
    await expect.poll(() => page.evaluate(() => Array.from(document.fonts)
      .filter(face => face.family === 'LXGW WenKai Mono' && face.status === 'loaded').length)).toBe(3);
  });

  test('login password visibility toggle works without controlled state', async ({ page }) => {
    await page.route('**/api/v1/auth/status', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ loggedIn: false, user: null }),
      }),
    );
    await page.route('**/api/v1/auth/lookup', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ ok: true, needsPasswordSetup: false }),
      }),
    );
    await page.goto('/login');
    await page.getByTestId('login-email').fill('tester@example.com');
    await page.getByRole('button', { name: '继续' }).click();

    const password = page.getByLabel('登录密码');
    await expect(password).toHaveAttribute('type', 'password');
    const showPassword = page.getByRole('button', { name: '显示内容' });
    await expect(showPassword).toHaveAttribute('type', 'button');
    await showPassword.click();
    await expect(password).toHaveAttribute('type', 'text');
    await page.getByRole('button', { name: '隐藏内容' }).click();
    await expect(password).toHaveAttribute('type', 'password');
  });

  test('analysis page and nav entry are removed after login', async ({ page }) => {
    await login(page);
    await page.goto('/analysis');

    await expect(page.getByRole('heading', { name: '页面未找到' })).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole('link', { name: '分析' })).toHaveCount(0);
    await expect(page.getByRole('link', { name: '时间线' })).toBeVisible();
    await expect(page.getByRole('button', { name: '研究' })).toBeVisible();
    await expect(page.getByRole('button', { name: '任务中心' })).toBeVisible();
    await expect(page.getByRole('link', { name: '问股' })).toHaveCount(0);
    await expect(page.getByText('历史分析', { exact: true })).toHaveCount(0);
  });

  test('legacy chat URL redirects to dashboard', async ({ page }) => {
    await mockAuthenticatedSession(page);
    await page.goto('/chat');
    await expect(page).toHaveURL(/\/dashboard$/);
    await expect(page.getByRole('link', { name: '问股' })).toHaveCount(0);
    await expect(page.getByRole('link', { name: '分析' })).toHaveCount(0);
  });

  test('shell remains usable without horizontal overflow at all required breakpoints', async ({
    page,
  }) => {
    await mockAuthenticatedSession(page);
    const viewports = [{ width: 1280, height: 900 }, { width: 1440, height: 1000 }, { width: 1920, height: 1080 }];

    for (const viewport of viewports) {
      await page.setViewportSize(viewport);
      await page.goto('/timeline');
      await expect(page.getByRole('heading', { name: '投资时间线' })).toBeVisible();
      await expect(page.getByTestId('desktop-main-nav')).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
      ).toBe(true);
    }
  });

  test('timeline filter rows use equal-height controls', async ({ page }) => {
    await mockAuthenticatedSession(page);
    await page.goto('/timeline');
    await page.getByTestId('global-market-switch').click();
    for (const label of ['全部', '财报', '宏观']) {
      await expect(page.getByRole('button', { name: label, exact: true })).toBeVisible();
    }
    await expect(page.getByRole('button', { name: '笔记', exact: true })).toHaveCount(0);
    await expect(page.getByRole('button', { name: '财经事件', exact: true })).toHaveCount(0);
    const filterButton = await page.getByRole('button', { name: '财报', exact: true }).boundingBox();
    const datePicker = await page.getByTestId('investment-timeline').getByRole('button', { name: /\d{4}年/ }).boundingBox();
    expect(filterButton?.height).toBe(datePicker?.height);
  });

  test('settings and theme navigation entries are removed after login', async ({ page }) => {
    await login(page);

    await expect(page.getByRole('link', { name: '设置' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: '切换主题' })).toHaveCount(0);
  });
});

test('investment feed shows earnings and macro details across viewports', async ({ page }) => {
  await mockAuthenticatedSession(page);
  const base = { market: 'US', related_symbols: ['NVDA', 'AMD'], symbol: null, calendar_type: null, actionability: 'watch', impact: null, impact_score: null, importance_score: null, event_type: null };
  const items = [
    { ...base, id: 'finance_event:6', source_type: 'finance_event', source_id: 6, calendar_type: 'earnings', symbol: 'NVDA', related_symbols: ['NVDA'], event_time: '2026-09-06T02:00:00Z', category: 'event', title: 'NVDA 财报', summary: '', importance: 'high', importance_score: 9, detail_type: 'event', detail_payload: { counter_name: 'NVIDIA', reporting_period: 'Q3', market_session: 'amc', currency: 'USD', eps_estimate: 1.32, all_day: true, source_providers: ['longbridge', 'yfinance'] } },
    { ...base, id: 'finance_event:2', source_type: 'finance_event', source_id: 2, calendar_type: 'macro', related_symbols: [], event_time: '2026-09-06T00:30:00Z', category: 'event', title: '美国消费者价格指数（CPI）', summary: '关注核心通胀与利率预期的变化，以及对成长股估值的影响。', importance: 'critical', detail_type: 'event', detail_payload: { content: '美国消费者价格指数发布。' } },
    { ...base, id: 'finance_event:1', source_type: 'finance_event', source_id: 1, calendar_type: 'macro', related_symbols: [], event_time: '2026-09-04T00:30:00Z', category: 'event', title: '美国非农就业人数', summary: '关注新增就业人数和失业率的变化。', importance: 'high', detail_type: 'event', detail_payload: { content: '美国非农就业数据发布。' } },
  ];
  await page.route('**/api/v1/timeline?**', route => route.fulfill({ json: { items, total: items.length, next_cursor: null, has_more: false, limit: 20 } }));
  await page.clock.setFixedTime(new Date('2026-09-09T08:00:00Z'));
  for (const width of [390, 768, 1024, 1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.goto('/timeline');
    const cards = page.getByTestId('timeline-item');
    await expect(cards).toHaveCount(3);
    await expect(page.getByTestId('timeline-columns')).toHaveCount(2);
    const widths = await cards.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().width));
    expect(new Set(widths).size).toBe(1);
    if (width >= 1280) expect(widths[0]).toBe(608);
    await expect(cards.first()).toContainText('EPS 预期 $1.32');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    const columns = page.getByTestId('timeline-columns').first();
    const columnCount = width >= 768 ? '2' : '1';
    await expect(columns).toHaveCSS('column-count', columnCount);
    const wrappers = columns.locator(':scope > div');
    for (const wrapper of await wrappers.all()) {
      await expect(wrapper).toHaveCSS('break-inside', 'avoid');
      expect(await wrapper.evaluate(el => el.getClientRects().length)).toBe(1);
    }
    expect(await cards.evaluateAll(nodes => nodes.map(card => card.getAttribute('aria-label'))))
      .toEqual(items.map(item => `查看${item.title}`));
    await page.screenshot({ path: `test-results/timeline-${width}.png`, fullPage: true });
  }
  await page.getByRole('button', { name: '查看美国消费者价格指数（CPI）' }).click();
  await expect(page.getByRole('dialog')).toContainText('美国消费者价格指数发布。');
});
