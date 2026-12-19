import { expect, test } from '@playwright/test';

const snapshot = {
  market: 'CN', code: '510300.SH', name: '沪深300ETF', tradeDate: '2026-08-28',
  category: '宽基', theme: '沪深300', riskGroup: 'CN_EQUITY', enabled: true,
  rank: 2, action: 'BUY', state: 'TRENDING', compositeScore: 85,
  referencePrice: 4.8, ma10Ratio: 0.03, ma20Ratio: 0.05,
  rs5D: 0.02, rs10D: 0.04, rs20D: 0.06, scoreComponents: {}, diagnostics: {},
};
const history = [0, 1, 2, 3, 4].map(index => ({
  ...snapshot, tradeDate: `2026-08-${28 - index}`, referencePrice: 4.8 - index * 0.1,
  compositeScore: 85 - index * 3, rank: 2 + index,
  rs5D: 0.02 - index * 0.003, rs10D: 0.04 - index * 0.005, rs20D: 0.06 - index * 0.005,
}));

for (const width of [1280, 1440, 1920]) {
  for (const theme of ['light', 'dark']) {
    test(`ETF table details render all four history charts at ${width}px in ${theme}`, async ({ page }, testInfo) => {
      await page.addInitScript(value => localStorage.setItem('theme', value), theme);
      await page.addInitScript(() => {
        const original = CanvasRenderingContext2D.prototype.fillText;
        CanvasRenderingContext2D.prototype.fillText = function (text, x, y, maxWidth) {
          if (this.font.includes('LXGW WenKai Mono')) this.canvas.dataset.wenkai = 'true';
          if (text.startsWith('查看日 ')) {
            const transform = this.getTransform();
            // KLineCharts draws centered labels using a left-aligned fillText call.
            const center = x + (maxWidth ?? this.measureText(text).width) / 2;
            this.canvas.dataset.researchMarkerX = String((transform.a * center + transform.e) / this.canvas.width);
          }
          original.call(this, text, x, y, maxWidth);
        };
      });
      await page.setViewportSize({ width, height: 900 });
      await page.route('**/api/v1/**', async route => {
        const pathname = new URL(route.request().url()).pathname;
        if (pathname.endsWith('/preview/status') || pathname.endsWith('/preview')) {
          await route.fulfill({ status: 404, json: {} });
          return;
        }
        let body: object = {};
        if (pathname === '/api/v1/auth/status') {
          body = { loggedIn: true, user: { uid: 1, username: 'Tester', role: 'user', extra: {} } };
        } else if (pathname.endsWith('/etf-rotation/rank-history')) {
          const dates = Array.from({ length: 44 }, (_, i) => new Date(Date.UTC(2026, 6, 16 + i)))
            .filter(day => day.getUTCDay() !== 0 && day.getUTCDay() !== 6)
            .slice(-30).map(day => day.toISOString().slice(0, 10));
          body = { market: 'CN', dates, officialCount: dates.length, previewDate: null,
            generatedAt: '2026-08-28T10:50:00Z', previewTime: null,
            series: Array.from({ length: 40 }, (_, i) => ({
              code: `ETF${i}.SH`, name: `轮动 ETF ${i + 1}`,
              ranks: dates.map((_, j) => i === 2 && j === 15 ? null : (i + Math.floor(j / 3)) % 40 + 1),
            })),
          };
        } else if (pathname.endsWith('/etf-rotation/dates')) {
          body = { market: 'CN', latest: snapshot.tradeDate, items: [snapshot.tradeDate] };
        } else if (pathname.endsWith('/etf-rotation/ranking') || pathname.endsWith('/etf-rotation/candidates')) {
          body = { market: 'CN', tradeDate: snapshot.tradeDate, universeSize: 1, dataReadyCount: 1,
            dataCoverage: 1, rankableSize: 1, rankableCoverage: 1, warnings: [], marketSnapshot: null, items: [snapshot] };
        } else if (pathname.endsWith('/market-data/forward-returns')) {
          body = { items: [{ code: snapshot.code, forward_return_3d: .03, forward_return_5d: -.02, forward_return_10d: null, forward_return_20d: null }] };
        } else if (pathname.endsWith('/market-data/daily-bars/510300.SH')) {
          expect(new URL(route.request().url()).searchParams.get('end_date')).toBeNull();
          body = { symbol: snapshot.code, market: 'CN', interval: '1d', adjustment: 'forward', source: 'database',
            items: Array.from({ length: 130 }, (_, i) => ({
              trade_date: new Date(Date.UTC(2026, 4, 20 + i)).toISOString().slice(0, 10),
              open: 4 + i * 0.01, high: 4.1 + i * 0.01, low: 3.9 + i * 0.01,
              close: 4.02 + i * 0.01, volume: 100000 + i * 1000, amount: 400000,
            })),
          };
        } else if (pathname.endsWith('/etf-rotation/510300.SH')) {
          body = { market: 'CN', metadata: snapshot, latest: snapshot, history, marketSnapshot: null };
        }
        await route.fulfill({ json: body });
      });
      const errors: string[] = [];
      page.on('pageerror', error => errors.push(error.message));
      await page.goto('/research/etf-rotation');
      await expect(page.getByTestId('etf-export-excel')).toBeEnabled();
      const downloadPromise = page.waitForEvent('download');
      await page.getByTestId('etf-export-excel').click();
      const download = await downloadPromise;
      expect(download.suggestedFilename()).toBe(`ETF轮动_CN_${snapshot.tradeDate}_official.xlsx`);
      expect(await download.failure()).toBeNull();
      await download.saveAs(testInfo.outputPath('ranking.xlsx'));

      const rankingChart = page.getByTestId('etf-rank-history');
      await expect(rankingChart.locator('canvas')).toHaveCount(1);
      await rankingChart.scrollIntoViewIfNeeded();
      await expect(rankingChart.locator('canvas')).toHaveAttribute('data-wenkai', 'true');
      const chartBox = await rankingChart.locator('canvas').boundingBox();
      expect(chartBox!.height).toBeGreaterThan(300);
      expect(await rankingChart.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
      await rankingChart.screenshot({ path: testInfo.outputPath(`rank-history-${theme}-${width}.png`) });
      const row = page.getByTestId('etf-ranking-row');
      await expect(row.locator('[data-column="forwardReturn3D"]')).toHaveText('+3.00%');
      await expect(row.locator('[data-column="forwardReturn5D"]')).toHaveText('-2.00%');
      await expect(row.locator('[data-column="forwardReturn10D"]')).toHaveText('—');
      await expect(row.locator('[data-column="forwardReturn20D"]')).toHaveText('—');
      await row.getByTestId('row-research').click();
      const dialog = page.getByTestId('etf-detail-modal');
      await expect(dialog).toBeVisible();
      await page.getByRole('dialog').getByRole('tab', { name: '行情', exact: true }).click();
      const daily = page.getByRole('dialog').getByTestId('daily-kline-card');
      await daily.scrollIntoViewIfNeeded();
      await expect(daily.locator('canvas').first()).toBeVisible();
      await expect(daily.locator('canvas[data-wenkai]').first()).toBeAttached();
      await expect(daily).toContainText('查看日 2026-08-28 · ↓ 图中标记 · 行情至 2026-09-26');
      await daily.screenshot({ path: testInfo.outputPath(`daily-kline-${theme}-${width}.png`) });
      await daily.getByRole('button', { name: '定位查看日' }).click();
      await expect.poll(async () => Number(await daily.locator('canvas[data-research-marker-x]').first()
        .getAttribute('data-research-marker-x'))).toBeCloseTo(0.5, 1);
      await daily.screenshot({ path: testInfo.outputPath(`daily-marker-${theme}-${width}.png`) });
      await daily.getByRole('button', { name: '最新行情' }).click();
      await page.getByRole('dialog').getByRole('tab', { name: 'ETF 轮动', exact: true }).click();
      const charts = dialog.getByTestId('rotation-history-charts');
      await expect(charts.locator('canvas')).toHaveCount(4);
      for (const label of ['价格与均线', '综合得分', '排名', '相对强度']) {
        const chart = charts.getByRole('img', { name: label, exact: true });
        await chart.scrollIntoViewIfNeeded();
        const canvas = chart.locator('canvas');
        await expect(canvas).toBeVisible();
        await expect.poll(async () => (await canvas.boundingBox())?.height ?? 0).toBeGreaterThan(200);
        expect((await canvas.boundingBox())!.width).toBeGreaterThan(180);
      }
      expect(await charts.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
      await charts.getByRole('img', { name: '价格与均线', exact: true }).scrollIntoViewIfNeeded();
      await page.screenshot({ path: testInfo.outputPath('etf-history.png') });
      await page.keyboard.press('Escape');
      await expect(dialog).not.toBeVisible();
      expect(errors).toEqual([]);
    });
  }
}

test('ETF history labels preview and a history error leaves the table usable', async ({ page }, testInfo) => {
  const previewDate = '2026-08-31';
  const current = { ...snapshot, rank: 1, tradeDate: previewDate };
  let failHistory = false;
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    let body: object = {};
    if (path === '/api/v1/auth/status') {
      body = { loggedIn: true, user: { uid: 1, username: 'Tester', role: 'user', extra: {} } };
    } else if (path.endsWith('/rank-history')) {
      if (failHistory) {
        await route.fulfill({ status: 503, json: { detail: 'History unavailable' } });
        return;
      }
      body = { market: 'CN', dates: [snapshot.tradeDate, previewDate], officialCount: 1,
        previewDate, previewTime: '2026-08-31T06:35:00Z', generatedAt: '2026-08-28T10:50:00Z',
        series: [{ code: snapshot.code, name: snapshot.name, ranks: [2, 1] }],
      };
    } else if (path.endsWith('/preview') || path.endsWith('/preview/status')) {
      body = { status: 'completed', market: 'CN', tradeDate: previewDate,
        previewTime: '2026-08-31T06:35:00Z', dataAsOf: '2026-08-31T06:34:00Z', provider: 'easyquotation_tencent',
        universeSize: 1, dataCoverage: 1, warnings: [], items: [current], marketSnapshot: null,
      };
    } else if (path.endsWith('/ranking')) {
      body = { market: 'CN', tradeDate: snapshot.tradeDate, universeSize: 1, dataReadyCount: 1,
        dataCoverage: 1, rankableSize: 1, rankableCoverage: 1, warnings: [], items: [snapshot], marketSnapshot: null };
    } else if (path.endsWith('/dates')) {
      body = { market: 'CN', latest: snapshot.tradeDate, items: [snapshot.tradeDate] };
    }
    await route.fulfill({ json: body });
  });
  await page.goto('/research/etf-rotation');
  await expect(page.getByTestId('research-mode-preview')).toHaveAttribute('aria-pressed', 'true');
  const chart = page.getByTestId('etf-rank-history');
  await expect(chart).toContainText('最后一个空心点为 Preview');
  await expect(chart.locator('canvas')).toHaveCount(1);
  await chart.screenshot({ path: testInfo.outputPath('rank-history-preview.png') });
  failHistory = true;
  await page.getByTestId('etf-rotation-refresh').click();
  await expect(chart.getByRole('button', { name: '重试排名历史' })).toBeVisible();
  await expect(page.getByRole('row').filter({ hasText: snapshot.code })).toBeVisible();
});

test('ETF ranking keeps rows on a returns outage and retries without a network diagnosis', async ({ page }) => {
  const message = '未来收益率暂时不可用，请稍后重试';
  let unavailable = true;
  await page.route('**/api/v1/**', async route => {
    const { pathname } = new URL(route.request().url());
    if (pathname.endsWith('/auth/status')) {
      return route.fulfill({ json: { loggedIn: true, user: { uid: 1, username: 'Tester', role: 'user' } } });
    }
    if (pathname.endsWith('/preview/status')) return route.fulfill({ status: 404, json: {} });
    if (pathname.endsWith('/ranking')) {
      return route.fulfill({ json: { market: 'CN', tradeDate: snapshot.tradeDate, items: [snapshot], warnings: [] } });
    }
    if (pathname.endsWith('/market-data/forward-returns')) {
      if (unavailable) return route.fulfill({ status: 503, json: { error: 'http_error', message, detail: null } });
      return route.fulfill({ json: { items: [{ code: snapshot.code, forward_return_3d: .03,
        forward_return_5d: null, forward_return_10d: null, forward_return_20d: null }] } });
    }
    return route.fulfill({ json: { market: 'CN', items: [], dates: [], series: [] } });
  });
  await page.goto('/research/etf-rotation?market=CN');
  const row = page.getByTestId('etf-ranking-row');
  await row.scrollIntoViewIfNeeded();
  await expect(page.getByText(message, { exact: true })).toBeVisible();
  await expect(page.getByText('服务端无法访问外部依赖')).toHaveCount(0);
  await expect(row).toContainText(snapshot.name);
  unavailable = false;
  await page.getByRole('button', { name: '重试收益率' }).click();
  await expect(row.locator('[data-column="forwardReturn3D"]')).toHaveText('+3.00%');
  await expect(row.locator('[data-column="forwardReturn20D"]')).toHaveText('—');
  await expect(page.getByText(message)).toHaveCount(0);
});
