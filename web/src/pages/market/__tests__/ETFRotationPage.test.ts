import { createPinia, setActivePinia } from 'pinia';
import { useMarketStore } from '@/stores/marketStore';
import StockDetailDialog from '@/components/stocks/StockDetailDialog.vue';
import { metricLabel } from '@/i18n/labels';
import { exportExcel } from '@/utils/excelExport';
import { marketDataApi } from '@/api/marketData';
import ETFRotationHistoryCharts from '@/components/etf-rotation/ETFRotationHistoryCharts.vue';
import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ETFMarket, ETFMomentumSnapshot } from '@/types/etfRotation';
import { indicatorDescriptions } from '@/components/etf-rotation/indicatorDescriptions';
import ETFRotationPage from '../ETFRotationPage.vue';

vi.mock('@/utils/excelExport', () => ({ exportExcel: vi.fn().mockResolvedValue(undefined) }));

const apiMocks = vi.hoisted(() => ({
  rankHistory: vi.fn(),
  ranking: vi.fn(),
  candidates: vi.fn(),
  dates: vi.fn(),
  detail: vi.fn(), previewDetail: vi.fn(), detailHistory: vi.fn(),
  run: vi.fn(),
  preview: vi.fn(), previewStatus: vi.fn(),
}));

vi.mock('@/api/etfRotation', () => ({
  etfRotationApi: apiMocks,
}));

vi.mock('@/api/marketData', () => ({ marketDataApi: { forwardReturns: vi.fn().mockResolvedValue({ items: [] }), dailyBars: vi.fn().mockResolvedValue({ items: [] }) } }));

vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock('@/components/app/AppDatePicker.vue', () => ({
  default: {
    inheritAttrs: false,
    props: ['modelValue', 'label', 'availableDates', 'clearable', 'disabled'],
    emits: ['update:modelValue'],
    template:
      '<label>{{ label }}<input data-testid="etf-rotation-date" type="text" :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" /></label>',
  },
}));

vi.mock('@/components/etf-rotation/ETFRotationHistoryCharts.vue', () => ({
  default: { props: ['history'], template: '<div data-testid="rotation-history-charts" />' },
}));

function snapshot(overrides: Partial<ETFMomentumSnapshot> = {}): ETFMomentumSnapshot {
  return {
    id: 1,
    market: 'CN',
    tradeDate: '2026-08-25',
    code: '588000.SH',
    name: '科创50ETF',
    category: 'BROAD_INDEX',
    theme: 'STAR50',
    riskGroup: 'BROAD_GROWTH',
    enabled: true,
    ret1D: 0.011,
    ret3D: 0.018,
    ret5D: 0.0234,
    ret10D: -0.012,
    ret20D: 0.04,
    rank1D: 4,
    rank3D: 2,
    rank5D: 3,
    rank10D: 5,
    rank20D: 6,
    pctRank1D: 90,
    pctRank3D: 92,
    pctRank5D: 85,
    pctRank10D: 80,
    pctRank20D: 70,
    previous3dReturn: 0.004,
    previous5dReturn: 0.01,
    momentumAcceleration3D: 0.014,
    momentumAcceleration5D: 0.0134,
    rankChange1D: 1,
    rankChange3D: 2,
    rankChange5D: 4,
    ma10Ratio: 0.015,
    ma20Ratio: 0.02,
    volumeRatio5D: 1.2,
    avgAmount20D: 1000,
    realizedVol20D: 0.2,
    referencePrice: 100,
    stopLossPct: 0.05,
    suggestedStopPrice: 95,
    distanceFrom20dHigh: -0.01,
    weightedSlope5D: 0.012,
    weightedSlope10D: 0.01,
    weightedSlope15D: 0.008,
    annualizedSlope5D: 1.5,
    annualizedSlope10D: 1.2,
    annualizedSlope15D: 0.9,
    trendR215D: 0.9,
    trendQuality15D: 0.81,
    signedEfficiencyRatio10D: 0.8,
    trendAcceleration: 0.3,
    rs5D: 0.025,
    rs10D: 0.03,
    rs20D: 0.03,
    relativeStrengthReady: true,
    maxDrawdown20D: -0.05,
    momentumScore: 80.1,
    momentumStrengthScore: 80.1,
    trendQualityScore: 85,
    relativeStrengthScore: 82,
    accelerationScore: 75,
    efficiencyScore: 88,
    compositeScore: 82.5,
    rank: 3,
    entryScore: 88.2,
    absoluteTrendEligible: true,
    liquidityEligible: true,
    action: 'BUY',
    state: 'TRENDING',
    overheated: false,
    candidateRank: 1,
    isCandidate: true,
    trendDurationDays: 8,
    scoreComponents: { baseMomentum: 70 },
    diagnostics: {},
    generatedAt: '2026-08-25T10:40:00+00:00',
    ...overrides,
  };
}

function rankingPayload(market: ETFMarket, tradeDate: string, item: ETFMomentumSnapshot) {
  return {
    market,
    tradeDate,
    universeSize: market === 'US' ? 49 : 40,
    dataReadyCount: market === 'US' ? 49 : 40,
    dataCoverage: 1,
    rankableSize: market === 'US' ? 49 : 40,
    rankableCoverage: 1,
    generatedAt: `${tradeDate}T10:40:00Z`,
    warnings: [],
    marketSnapshot: {
      market, tradeDate, regime: 'RISK_ON', positive5dBreadth: 0.8, aboveMa10Breadth: 0.7,
      benchmarkCode: market === 'US' ? 'SPY.US' : '510300.SH',
      benchmarkClose: 100, benchmarkRet5D: 0.02, benchmarkMa10Ratio: 0.03,
      benchmarkWeightedSlope10D: 0.01, benchmarkTrend: 'POSITIVE',
    },
    changes: {
      previousTradeDate: '2026-08-22', newBuys: [], newExits: [], newEmerging: [],
      newCooling: [], regimeChange: null, rankMovers: [],
    },
    items: [item],
  };
}

function mockPreview(payload: Record<string, unknown> | null) {
  apiMocks.preview.mockResolvedValue(payload);
  const rows = payload?.snapshots ?? payload?.items;
  apiMocks.previewStatus.mockResolvedValue(payload ? {
    status: payload.status, market: payload.market, tradeDate: payload.tradeDate,
    previewTime: payload.previewTime, dataAsOf: payload.dataAsOf, provider: payload.provider,
    snapshotCount: Array.isArray(rows) ? rows.length : 0, warnings: payload.warnings ?? [],
  } : null);
  apiMocks.previewDetail.mockImplementation(async (code: string, market: string, date?: string) => {
    const row = (payload?.items as ETFMomentumSnapshot[] ?? []).find(row => row.code === code && (!date || row.tradeDate === date));
    if (!row || payload?.status !== 'completed') throw { response: { status: 404 } };
    return { market, metadata: row, latest: row, history: [], marketSnapshot: payload.marketSnapshot };
  });
}

describe('ETFRotationPage', () => {
  beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
    apiMocks.rankHistory.mockResolvedValue({ market: 'CN', dates: [], series: [], officialCount: 0 });
    apiMocks.dates.mockImplementation(async (market: ETFMarket = 'CN') => (
      market === 'US'
        ? { market: 'US', latest: '2026-08-20', items: ['2026-08-20'] }
        : { market: 'CN', latest: '2026-08-25', items: ['2026-08-25', '2026-08-21'] }
    ));
    apiMocks.ranking.mockImplementation(async (market: ETFMarket = 'CN', tradeDate?: string) => {
      if (market === 'US') {
        const date = tradeDate || '2026-08-20';
        const item = snapshot({
          market: 'US',
          tradeDate: date,
          code: 'SPY.US',
          name: 'SPDR S&P 500 ETF',
          theme: 'SP500',
          riskGroup: 'BROAD_MARKET',
        });
        return rankingPayload('US', date, item);
      }
      const date = tradeDate || '2026-08-25';
      const item = snapshot({
        tradeDate: date,
        code: date === '2026-08-21' ? '159915.SZ' : '588000.SH',
        name: date === '2026-08-21' ? '创业板ETF' : '科创50ETF',
        ret1D: date === '2026-08-21' ? 0.02 : 0.011,
      });
      return rankingPayload('CN', date, item);
    });
    apiMocks.candidates.mockImplementation(async (market: ETFMarket = 'CN', tradeDate?: string) => {
      if (market === 'US') {
        const date = tradeDate || '2026-08-20';
        const candidate = snapshot({
          market: 'US',
          tradeDate: date,
          code: 'SPY.US',
          name: 'SPDR S&P 500 ETF',
          theme: 'SP500',
          riskGroup: 'BROAD_MARKET',
        });
        const exit = snapshot({ market: 'US', tradeDate: date, code: 'QQQ.US', name: 'Invesco QQQ',
          action: 'EXIT', state: 'COOLING', isCandidate: false, candidateRank: null });
        return {
          market: 'US',
          tradeDate: date,
          items: [candidate, exit],
          candidates: [candidate],
          exits: [exit],
        };
      }
      const date = tradeDate || '2026-08-25';
      const candidate = snapshot({
        tradeDate: date,
        code: date === '2026-08-21' ? '159915.SZ' : '588000.SH',
        name: date === '2026-08-21' ? '创业板ETF' : '科创50ETF',
      });
      const exit = snapshot({ tradeDate: date, code: '510050.SH', name: '上证50ETF',
        action: 'EXIT', state: 'COOLING', isCandidate: false, candidateRank: null });
      return {
        market: 'CN',
        tradeDate: date,
        items: [candidate, exit],
        candidates: [candidate],
        exits: [exit],
      };
    });
    apiMocks.detail.mockImplementation(async (code: string, market: ETFMarket = 'CN', _limit?: number, tradeDate = '2026-08-25') => {
      const item = snapshot({ code, market, tradeDate, name: market === 'US' ? 'SPDR S&P 500 ETF' : '科创50ETF' });
      return { market, metadata: item, latest: item, history: [item], marketSnapshot: null };
    });
    mockPreview(null);
  });

  afterEach(() => {
    document.body.innerHTML = '';
    vi.clearAllMocks();
  });

  it('exports loaded ranking values without requesting data and recovers from export failure', async () => {
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    const requests = apiMocks.ranking.mock.calls.length;
    await wrapper.get('[data-testid="etf-export-excel"]').trigger('click');
    await flushPromises();
    const [file, , columns, rows] = vi.mocked(exportExcel).mock.calls.at(-1)!;
    expect(file).toContain('2026-08-25_official.xlsx');
    expect(columns.map(column => column.label)).toContain('代码');
    expect(rows.length).toBeGreaterThan(0);
    expect(rows[0]).toHaveLength(columns.length);
    expect(apiMocks.ranking).toHaveBeenCalledTimes(requests);
    vi.mocked(exportExcel).mockRejectedValueOnce(new Error('download failed'));
    await wrapper.get('[data-testid="etf-export-excel"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="etf-export-excel"]').attributes('disabled')).toBeUndefined();
    wrapper.unmount();
  });

  it('keeps 5D and 20D in the ranking and full returns in detail', async () => {
    const wrapper = mount(ETFRotationPage, { attachTo: document.body });
    await flushPromises();

    expect(document.body.textContent).toContain('科创50ETF');
    expect(wrapper.findAll('thead th')).toHaveLength(18);
    expect(wrapper.text()).toContain('持续天数');
    await wrapper.get('tbody tr').get('[data-testid="row-research"]').trigger('click');
    await flushPromises();
    await vi.waitFor(() => expect(document.body.textContent).toContain('+1.10%'));
    expect(document.body.textContent).toContain('+2.34%');
    expect(document.body.textContent).toContain('-1.20%');
    expect(document.body.textContent).toContain('+4.00%');
    expect(document.body.textContent).toContain('+1.80%');
    expect(document.body.textContent).toContain('-5.0%');
    expect(document.body.textContent).toContain('¥95.00');
    expect(document.body.textContent).toContain('#3');
    expect(document.body.textContent).toContain('+4');
    expect(apiMocks.ranking).toHaveBeenCalledWith('CN', undefined);
    expect(document.body.querySelector('[aria-label="查看 3D 说明"]')).not.toBeNull();
    expect(document.body.querySelector('[aria-label="查看 入场 说明"]')).not.toBeNull();
  });

  it('documents both explanations and the complete fast-rotation formulas in indicator hints', () => {
    expect(indicatorDescriptions.momentum).toContain('动量强度分');
    expect(indicatorDescriptions.momentum).toContain('0.30×PctRank(Return3)');
    expect(indicatorDescriptions.composite).toContain('当前强势越全面');
    expect(indicatorDescriptions.relativeStrength).toContain('RS_N = ETF Return_N − Benchmark Return_N');
    expect(indicatorDescriptions.acceleration).toContain('Acc3 =');
    expect(indicatorDescriptions.composite).toContain('0.25×Acceleration');
    expect(indicatorDescriptions.entry).toContain('BUY 阈值为 70');
    expect(indicatorDescriptions.breadth).toContain('RankableCount');
    expect(indicatorDescriptions.stop).toContain('RealizedVol20/√252');
    expect(indicatorDescriptions.trendDuration).toContain('三个条件至少满足两个');
    expect(indicatorDescriptions.trendDuration).toContain('立即归零');
  });

  it('loads the latest snapshot on mount and fills the date picker', async () => {
    const wrapper = mount(ETFRotationPage, { attachTo: document.body });
    await flushPromises();

    expect(apiMocks.dates).toHaveBeenCalledWith('CN');
    expect(apiMocks.ranking).toHaveBeenCalledWith('CN', undefined);
    expect(apiMocks.candidates).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="etf-rotation-trade-date"]').text()).toBe('2026-08-25');
    expect(wrapper.get('[data-testid="etf-rotation-date"]').element).toHaveProperty('value', '2026-08-25');
    expect(wrapper.text()).toContain('科创50ETF');
  });

  it('keeps every control in the snapshot action bar the same height', async () => {
    const wrapper = mount(ETFRotationPage);
    await flushPromises();

    const controls = [
      wrapper.get('[data-testid="etf-rotation-refresh"]'),
      wrapper.get('[data-testid="etf-rotation-run"]'),
    ];
    controls.forEach(control => expect(control.classes()).toContain('h-10'));
  });

  it.each([
    [0, '最高相关性 0%'], [0.811, '最高相关性 81%'], [null, '相关性数据不足'],
  ] as const)('shows official candidate correlation %s without treating zero as missing', async (maxWithUniverse, text) => {
    const item = snapshot({ diagnostics: { correlation: { status: 'ready', maxWithUniverse } } });
    apiMocks.ranking.mockResolvedValueOnce(rankingPayload('CN', item.tradeDate, item));
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    expect(wrapper.get('[data-testid="rotation-candidate"]').text()).toContain(text);
    wrapper.unmount();
  });

  it('separates current candidates from unlimited exits and renders today changes', async () => {
    const current = snapshot({ state: 'EMERGING' });
    const change = {
      code: current.code, name: current.name, currentState: current.state, currentAction: current.action, currentRank: current.rank,
      previousState: 'NEUTRAL' as const,
      previousAction: null,
      previousRank: 8,
      rankChange: 5,
      compositeScoreChange: 7.2,
    };
    apiMocks.ranking.mockResolvedValueOnce({
      ...rankingPayload('CN', '2026-08-25', current),
      items: [current, snapshot({ code: '510050.SH', name: '上证50ETF', action: 'EXIT', isCandidate: false })],
      changes: {
        previousTradeDate: '2026-08-22',
        newBuys: [change],
        newExits: [],
        newEmerging: [change],
        newCooling: [],
        regimeChange: { from: 'NEUTRAL', to: 'RISK_ON' },
        rankMovers: [change],
      },
    });
    const wrapper = mount(ETFRotationPage);
    await flushPromises();

    expect(wrapper.get('[data-testid="rotation-candidate"]').text()).toContain('科创50ETF');
    expect(wrapper.get('[data-testid="rotation-exit"]').text()).toContain('上证50ETF');
    expect(wrapper.get('[data-testid="etf-regime-change"]').text()).toContain('中性 → 风险偏好');
    expect(wrapper.get('[data-testid="etf-change-newBuy"]').text()).toContain('综合分 Δ +7.2');
    expect(wrapper.get('[data-testid="etf-change-newEmerging"]').text()).toContain('NEUTRAL → EMERGING');
    expect(wrapper.get('[data-testid="etf-rank-mover"]').text()).toContain('#8 · 百分比暂无 → #3 · 前 7.5% (+5)');
  });

  it('loads the selected date directly without candidates or full preview requests', async () => {
    const wrapper = mount(ETFRotationPage, { attachTo: document.body });
    await flushPromises();

    await wrapper.get('[data-testid="etf-rotation-date"]').setValue('2026-08-21');
    await flushPromises();

    expect(apiMocks.ranking.mock.calls).toEqual([['CN', undefined], ['CN', '2026-08-21']]);
    expect(apiMocks.preview).not.toHaveBeenCalled();
    expect(apiMocks.previewStatus).toHaveBeenCalledTimes(1);
    expect(apiMocks.candidates).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="etf-rotation-trade-date"]').text()).toBe('2026-08-21');
    expect(wrapper.text()).toContain('创业板ETF');
    expect(wrapper.text()).not.toContain('科创50ETF');
    await wrapper.get('[data-testid="rotation-candidate"]').trigger('click');
    await flushPromises();
    await vi.waitFor(() => expect(apiMocks.detail).toHaveBeenLastCalledWith('159915.SZ', 'CN', 60, '2026-08-21'));
    expect(marketDataApi.dailyBars).not.toHaveBeenCalled();
  });

  it('isolates a failed historical official ranking after switching to preview', async () => {
    mockPreview({ ...rankingPayload('CN', '2026-08-25', snapshot({ name: '测试预演ETF' })), status: 'completed', previewTime: '2026-08-25T06:00:00Z' });
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    let fail!: (err: Error) => void;
    apiMocks.ranking.mockReturnValueOnce(new Promise((_, reject) => { fail = reject; }));
    await wrapper.get('[data-testid="etf-rotation-date"]').setValue('2026-08-21');
    await flushPromises();
    await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="rotation-candidate"]').text()).toContain('测试预演ETF');
    fail(new Error('历史正式失败'));
    await flushPromises();
    expect(wrapper.get('[data-testid="rotation-candidate"]').text()).toContain('测试预演ETF');
    expect(wrapper.text()).not.toContain('历史正式失败');
    await wrapper.get('[data-testid="research-mode-official"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="rotation-candidate"]').text()).toContain('创业板ETF');
    expect(apiMocks.ranking).toHaveBeenLastCalledWith('CN', '2026-08-21');
    wrapper.unmount();
  });

  it('isolates previous market regime after 404 when switching markets', async () => {
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    expect(wrapper.get('[data-testid="research-trade-date"]').text()).toContain('2026-08-25');
    expect(wrapper.text()).toContain('510300.SH');
    apiMocks.ranking.mockRejectedValueOnce({ response: { status: 404 } });
    useMarketStore().market = 'US';
    await flushPromises();
    expect(wrapper.get('[data-testid="research-trade-date"]').text()).not.toContain('2026-08-25');
    expect(wrapper.text()).not.toContain('510300.SH');
    expect(wrapper.find('[data-testid="rotation-candidate"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it('resets the selected date and reloads US snapshots when switching markets', async () => {
    const wrapper = mount(ETFRotationPage, { attachTo: document.body });
    await flushPromises();
    await wrapper.get('[data-testid="etf-rotation-date"]').setValue('2026-08-21');
    await flushPromises();

    useMarketStore().market = 'US';
    await flushPromises();

    expect(apiMocks.dates).toHaveBeenLastCalledWith('US');
    expect(apiMocks.ranking).toHaveBeenCalledWith('US', undefined);
    expect(apiMocks.ranking).not.toHaveBeenCalledWith('US', '2026-08-21');
    expect(apiMocks.ranking).toHaveBeenLastCalledWith('US', undefined);
    expect(apiMocks.candidates).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="etf-rotation-trade-date"]').text()).toBe('2026-08-20');
    expect(wrapper.get('[data-testid="etf-rotation-date"]').element).toHaveProperty('value', '2026-08-20');
    expect(wrapper.text()).toContain('SPDR S&P 500 ETF');
    expect(wrapper.text()).not.toContain('创业板ETF');
    expect(wrapper.text()).toContain('$95.00');
  });

  it.each(['Enter', ' '])('expands the ranking chart with %s', async (key) => {
    const wrapper = mount(ETFRotationPage, { attachTo: document.body });
    await flushPromises();
    const row = wrapper.get('[data-testid="etf-ranking-row"]');
    expect(row.attributes('tabindex')).toBe('0');
    await row.trigger('keydown', { key });
    expect(row.attributes('aria-expanded')).toBe('true');
    expect(wrapper.find('[data-testid="instrument-chart-row"]').exists()).toBe(true);
    expect(document.body.querySelector('[role="dialog"]')).toBeNull();
    wrapper.unmount();
  });

  it('opens a centered viewport-bounded detail modal with factor and raw metrics', async () => {
    mount(ETFRotationPage, { attachTo: document.body });
    await flushPromises();
    const candidate = document.body.querySelector('[data-testid="rotation-candidate"]') as HTMLElement;
    candidate.click();
    await flushPromises();

    const modal = document.body.querySelector('[data-testid="etf-detail-modal"]');
    expect(modal).not.toBeNull();
    const shell = modal?.closest('[role="dialog"]');
    expect(shell?.className).toContain('max-h-[calc(100dvh-2rem)]');
    expect(shell?.className).toContain('sm:max-w-4xl');
    expect(shell?.querySelector('[role="tablist"]')?.textContent).toContain('持仓');
    expect(document.body.querySelector('[data-testid="etf-factor-grid"]')?.className)
      .toContain('grid-cols-[repeat(auto-fit,minmax(9rem,1fr))]');
    expect(document.body.querySelector('[data-testid="etf-raw-metrics-grid"]')?.className)
      .toContain('grid-cols-[repeat(auto-fit,minmax(11rem,1fr))]');
    expect(document.body.textContent).toContain('Raw Metrics');
    expect(modal?.textContent).not.toContain('持续天数');
    expect(document.body.textContent).toContain('Weighted Slope 15D');
    expect(document.body.textContent).toContain('RS10');
    expect(document.body.textContent).toContain('Signed ER10');
    expect(apiMocks.detail).toHaveBeenCalledWith('588000.SH', 'CN', 60, '2026-08-25');
    expect(marketDataApi.dailyBars).not.toHaveBeenCalled();
  });

  it('renders nullable actions and snapshot warnings without treating them as signals', async () => {
    const item = snapshot({ action: null, isCandidate: false, candidateRank: null, state: 'WEAK' });
    apiMocks.ranking.mockResolvedValueOnce({
      ...rankingPayload('CN', '2026-08-25', item),
      warnings: ['benchmark 510300.SH missing; latest valid snapshot retained'],
    });
    apiMocks.candidates.mockResolvedValueOnce({ market: 'CN', tradeDate: '2026-08-25', items: [] });

    const wrapper = mount(ETFRotationPage);
    await flushPromises();

    expect(wrapper.get('[role="alert"]').text()).toContain('benchmark 510300.SH missing');
    expect(wrapper.text()).not.toContain('WATCH');
  });

  it('defaults to preview when preview trade date is newer and does not call candidates', async () => {
    const official = snapshot({ tradeDate: '2026-08-25', name: '半导体ETF', code: '512480.SH', compositeScore: 74.1, rank: 6, action: 'HOLD', isCandidate: false });
    const previewItem = snapshot({
      tradeDate: '2026-09-10', name: '半导体ETF', code: '512480.SH',
      compositeScore: 81.3, rank: 2, candidateRank: 2, action: 'BUY', isCandidate: true, state: 'EMERGING',
      diagnostics: { correlation: { status: 'ready', maxWithUniverse: -0.17 } },
    });
    apiMocks.ranking.mockResolvedValue(rankingPayload('CN', '2026-08-25', official));
    mockPreview({
      status: 'completed',
      market: 'CN',
      tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:35:06Z',
      dataAsOf: '2026-09-10T06:34:57Z',
      provider: 'easyquotation_tencent',
      universeSize: 40,
      dataCoverage: 1,
      warnings: [],
      marketSnapshot: rankingPayload('CN', '2026-09-10', previewItem).marketSnapshot,
      items: [previewItem],
    });
    const wrapper = mount(ETFRotationPage);
    await flushPromises();

    expect(apiMocks.preview).toHaveBeenCalledWith('CN');
    expect(apiMocks.candidates).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="research-data-mode-badge"]').text()).toContain('盘中预演');
    expect(wrapper.get('[data-testid="research-data-as-of"]').text()).toContain(':');
    expect(wrapper.get('[data-testid="research-preview-time"]').text()).toContain(':');
    expect(wrapper.get('[data-testid="research-provider"]').text()).toBe('Tencent');
    expect(wrapper.get('[data-testid="rotation-candidate"]').text()).toContain('半导体ETF');
    expect(wrapper.get('[data-testid="rotation-candidate"]').text()).toContain('最高相关性 -17%');
    expect(wrapper.get('[data-testid="rotation-candidate-vs-official"]').text()).toContain('vs 正式');
    expect(wrapper.get('[data-testid="etf-preview-change-newBuy"]').text()).toContain('半导体ETF');
    expect(wrapper.find('[data-testid="etf-rotation-date"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="etf-rotation-run"]').exists()).toBe(false);
  });

  it('defaults to official when the same-day official snapshot is newer', async () => {
    const item = snapshot({ tradeDate: '2026-08-25' });
    apiMocks.ranking.mockResolvedValue({
      ...rankingPayload('CN', '2026-08-25', item),
      generatedAt: '2026-08-25T10:40:00Z',
    });
    mockPreview({
      status: 'completed',
      market: 'CN',
      tradeDate: '2026-08-25',
      previewTime: '2026-08-25T06:35:00Z',
      dataAsOf: '2026-08-25T06:34:00Z',
      provider: 'easyquotation_tencent',
      universeSize: 40,
      dataCoverage: 1,
      warnings: [],
      marketSnapshot: rankingPayload('CN', '2026-08-25', item).marketSnapshot,
      items: [item],
    });
    const wrapper = mount(ETFRotationPage);
    await flushPromises();

    expect(wrapper.get('[data-testid="research-data-mode-badge"]').text()).toContain('正式收盘');
    expect(apiMocks.candidates).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="etf-rotation-date"]').element).toHaveProperty('value', '2026-08-25');
    expect(wrapper.find('[data-testid="etf-preview-changes"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="etf-rotation-run"]').exists()).toBe(true);
  });

  it('keeps a manual preview/official choice after refresh', async () => {
    const official = snapshot({ tradeDate: '2026-08-25' });
    const previewItem = snapshot({ tradeDate: '2026-09-10', name: '半导体ETF', code: '512480.SH', isCandidate: true, action: 'BUY' });
    apiMocks.ranking.mockResolvedValue(rankingPayload('CN', '2026-08-25', official));
    mockPreview({
      status: 'completed', market: 'CN', tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:35:06Z', dataAsOf: '2026-09-10T06:34:57Z',
      provider: 'easyquotation_tencent', universeSize: 40, dataCoverage: 1, warnings: [],
      marketSnapshot: rankingPayload('CN', '2026-09-10', previewItem).marketSnapshot,
      items: [previewItem],
    });
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    expect(wrapper.get('[data-testid="research-data-mode-badge"]').text()).toContain('盘中预演');
    await wrapper.get('[data-testid="research-mode-official"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="research-data-mode-badge"]').text()).toContain('正式收盘');
    expect(apiMocks.candidates).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="etf-rotation-refresh"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="research-data-mode-badge"]').text()).toContain('正式收盘');
  });

  it('keeps official working when preview is missing', async () => {
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    expect(wrapper.get('[data-testid="research-mode-preview"]').attributes('disabled')).toBeDefined();
    expect(wrapper.get('[data-testid="research-data-mode-badge"]').text()).toContain('正式收盘');
    expect(wrapper.get('[data-testid="rotation-candidate"]').text()).toContain('科创50ETF');
  });

  it('refreshes the preview baseline after another close without moving the selected historical session', async () => {
    const preview = snapshot({ tradeDate: '2026-08-27' });
    mockPreview({ ...rankingPayload('CN', preview.tradeDate, preview), status: 'completed', previewTime: '2026-08-27T06:00:00Z' });
    apiMocks.ranking.mockResolvedValueOnce(rankingPayload('CN', '2026-08-25', snapshot({ action: 'HOLD' })));
    const wrapper = mount(ETFRotationPage);
    try {
      await flushPromises();
      expect(wrapper.find('[data-testid="etf-preview-change-newBuy"]').exists()).toBe(true);
      let finishDates!: () => void;
      apiMocks.dates.mockReturnValueOnce(new Promise(resolve => {
        finishDates = () => resolve({ market: 'CN', latest: '2026-08-26', items: ['2026-08-26', '2026-08-25'] });
      }));
      await wrapper.get('[data-testid="etf-rotation-refresh"]').trigger('click');
      await flushPromises();
      expect(wrapper.get('[data-testid="etf-preview-changes"]').text()).toContain('暂不可比较');
      expect(wrapper.find('[data-testid="etf-preview-change-newBuy"]').exists()).toBe(false);
      finishDates();
      await flushPromises();
      expect(apiMocks.ranking.mock.calls).toEqual([['CN', undefined], ['CN', '2026-08-26']]);
      expect(wrapper.get('[data-testid="research-official-trade-date"]').text()).toContain('2026-08-26');
      expect(wrapper.get('[data-testid="etf-preview-changes"]').text()).toContain('暂无相对上次正式收盘的新变化');
      await wrapper.get('[data-testid="research-mode-official"]').trigger('click');
      await flushPromises();
      expect(wrapper.get('[data-testid="etf-rotation-date"]').element).toHaveProperty('value', '2026-08-25');
      expect(apiMocks.ranking).toHaveBeenCalledTimes(2);
    } finally {
      wrapper.unmount();
    }
  });

  it('never compares against the old close when the latest preview baseline fails', async () => {
    const preview = snapshot({ tradeDate: '2026-08-27' });
    mockPreview({ ...rankingPayload('CN', preview.tradeDate, preview), status: 'completed', previewTime: '2026-08-27T06:00:00Z' });
    const wrapper = mount(ETFRotationPage);
    try {
      await flushPromises();
      apiMocks.dates.mockResolvedValueOnce({ market: 'CN', latest: '2026-08-26', items: ['2026-08-26', '2026-08-25'] });
      apiMocks.ranking.mockRejectedValueOnce(new Error('正式收盘基线暂不可用'));
      await wrapper.get('[data-testid="etf-rotation-refresh"]').trigger('click');
      await flushPromises();
      expect(apiMocks.ranking).toHaveBeenLastCalledWith('CN', '2026-08-26');
      expect(wrapper.get('[data-testid="rotation-candidate"]').text()).toContain('科创50ETF');
      expect(wrapper.get('[data-testid="etf-preview-changes"]').text()).toContain('暂不可比较');
      expect(wrapper.find('[data-testid="rotation-candidate-vs-official"]').exists()).toBe(false);
    } finally {
      wrapper.unmount();
    }
  });

  it('does not treat incomplete preview items as trading signals', async () => {
    const item = snapshot({ tradeDate: '2026-09-10', name: '半导体ETF', isCandidate: true, action: 'BUY' });
    mockPreview({
      status: 'failed',
      market: 'CN',
      tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:35:06Z',
      dataAsOf: null,
      provider: 'easyquotation_tencent',
      universeSize: 40,
      dataCoverage: 0,
      warnings: ['easyquotation tencent real failed'],
      marketSnapshot: null,
      items: [item],
    });
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="research-data-mode-badge"]').text()).toContain('盘中预演不可用');
    expect(wrapper.find('[data-testid="rotation-candidate"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="research-preview-reason"]').text()).toContain('easyquotation tencent real failed');
  });

  it('keeps preview latest while loading official history for charts', async () => {
    const official = snapshot({
      tradeDate: '2026-08-25', name: '半导体ETF', code: '512480.SH',
      compositeScore: 60, rank: 6, action: 'HOLD', isCandidate: false, state: 'TRENDING',
    });
    const previewItem = snapshot({
      tradeDate: '2026-09-10', name: '半导体ETF', code: '512480.SH',
      compositeScore: 81.3, rank: 2, candidateRank: 2, action: 'BUY', isCandidate: true, state: 'EMERGING',
    });
    apiMocks.ranking.mockResolvedValue(rankingPayload('CN', '2026-08-25', official));
    apiMocks.detail.mockResolvedValue({
      market: 'CN', metadata: official, latest: official, history: [official], marketSnapshot: null,
    });
    apiMocks.detailHistory.mockResolvedValue({ history: [official, previewItem] });
    mockPreview({
      status: 'completed',
      market: 'CN',
      tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:35:06Z',
      dataAsOf: '2026-09-10T06:34:57Z',
      provider: 'easyquotation_tencent',
      universeSize: 40,
      dataCoverage: 1,
      warnings: [],
      marketSnapshot: rankingPayload('CN', '2026-09-10', previewItem).marketSnapshot,
      items: [previewItem],
    });
    const wrapper = mount(ETFRotationPage, { attachTo: document.body });
    await flushPromises();
    (document.body.querySelector('[data-testid="rotation-candidate"]') as HTMLElement).click();
    await flushPromises();

    expect(apiMocks.detail).not.toHaveBeenCalled();
    expect(apiMocks.detailHistory).toHaveBeenCalledWith('512480.SH', 'CN', '2026-09-10');
    const modal = document.body.querySelector('[data-testid="etf-detail-modal"]');
    expect(modal?.textContent).toContain('81.3');
    expect(modal?.textContent).toContain('萌芽');
    expect(modal?.textContent).toContain('买入');
    expect(modal?.textContent).not.toContain('60.0');
    expect(modal?.querySelector('[data-testid="etf-detail-history"]')).not.toBeNull();
    const chartHistory = wrapper.getComponent(ETFRotationHistoryCharts).props('history');
    expect(chartHistory.map(row => row.tradeDate)).toEqual(['2026-08-25', '2026-09-10']);
    expect(chartHistory.map(row => row.isPreview)).toEqual([false, true]);

  });

  it('shows a sortable trend duration column in the ranking table', async () => {
    apiMocks.ranking.mockResolvedValueOnce({
      ...rankingPayload('CN', '2026-08-25', snapshot()),
      items: [
        snapshot({ code: 'A.SH', name: '久期ETF', trendDurationDays: 2, compositeScore: 90 }),
        snapshot({ code: 'B.SH', name: '长趋势ETF', trendDurationDays: 10, compositeScore: 80 }),
        snapshot({ code: 'C.SH', name: '中断ETF', trendDurationDays: 0, compositeScore: 70 }),
        snapshot({ code: 'D.SH', name: '未计算ETF', trendDurationDays: null, compositeScore: 60 }),
      ],
    });
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    const order = () => wrapper.findAll('[data-testid="etf-ranking-row"]').map(row => row.find('span.font-mono').text());
    const header = wrapper.findAll('th button').find(button => button.text().includes('持续天数'));
    expect(header).toBeTruthy();
    expect(wrapper.text()).toContain('持续天数');
    expect(order()).toEqual(['A.SH', 'B.SH', 'C.SH', 'D.SH']);
    await header!.trigger('click');
    expect(order()).toEqual(['B.SH', 'A.SH', 'C.SH', 'D.SH']);
    await header!.trigger('click');
    expect(order()).toEqual(['C.SH', 'A.SH', 'B.SH', 'D.SH']);
  });
  it.each([
    ['Rank', 'rank', 2, 10, 'asc'],
    ['ETF', 'name', 'Alpha', 'Beta', 'asc'],
    ['State', 'state', 'EMERGING', 'WEAK', 'asc'],
    ['Action', 'action', 'BUY', 'HOLD', 'asc'],
    ['Composite', 'compositeScore', 2, 10, 'desc'],
    ['Momentum', 'momentumStrengthScore', 2, 10, 'desc'],
    ['Trend Quality', 'trendQualityScore', 2, 10, 'desc'],
    ['Relative Strength', 'relativeStrengthScore', 2, 10, 'desc'],
    ['5D', 'ret5D', -0.1, 0.2, 'desc'],
    ['20D', 'ret20D', -0.1, 0.2, 'desc'],
    ['Rank Δ 1D', 'rankChange1D', -2, 10, 'desc'],
    ['Rank Δ 3D', 'rankChange3D', -2, 10, 'desc'],
    ['Rank Δ 5D', 'rankChange5D', -2, 10, 'desc'],
  ] as const)('sorts %s in both directions with stable ties and missing values last', async (label, key, low, high, direction) => {
    apiMocks.ranking.mockResolvedValueOnce({
      ...rankingPayload('CN', '2026-08-25', snapshot()),
      items: [
        snapshot({ code: 'B.SH', [key]: low }),
        snapshot({ code: 'D.SH', [key]: null }),
        snapshot({ code: 'C.SH', [key]: high }),
        snapshot({ code: 'A.SH', [key]: low }),
      ],
    });
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    const labels: Record<string, string> = { rank: 'rank', name: 'etf', state: 'state', action: 'action', compositeScore: 'composite', momentumStrengthScore: 'momentum', trendQualityScore: 'trendQuality', relativeStrengthScore: 'relativeStrength', ret5D: 'ret5D', ret20D: 'ret20D', rankChange1D: 'rankChange1D', rankChange3D: 'rankChange3D', rankChange5D: 'rankChange5D' };
    const header = wrapper.findAll('th').find(th => th.find('button').text() === metricLabel(labels[key]!).zh)!;
    const order = () => wrapper.findAll('[data-testid="etf-ranking-row"] span.font-mono').map(cell => cell.text());
    if (label !== 'Composite') await header.get('button').trigger('click');
    const ascending = ['A.SH', 'B.SH', 'C.SH', 'D.SH'];
    const descending = ['C.SH', 'A.SH', 'B.SH', 'D.SH'];
    expect(order()).toEqual(direction === 'asc' ? ascending : descending);
    expect(header.attributes('aria-sort')).toBe(direction === 'asc' ? 'ascending' : 'descending');
    await header.get('button').trigger('click');
    expect(order()).toEqual(direction === 'asc' ? descending : ascending);
    expect(apiMocks.detail).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('loads only status for official, lazily downloads Preview once, and refreshes the visible mode', async () => {
    mockPreview({ ...rankingPayload('CN', '2026-08-25', snapshot()), status: 'completed', previewTime: '2026-08-25T06:00:00Z', dataAsOf: null, provider: 'yfinance' });
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenCalledWith('CN', undefined);
    expect(apiMocks.previewStatus).toHaveBeenCalledTimes(1);
    expect(apiMocks.preview).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="research-data-mode-badge"]').text()).toContain('正式收盘');
    await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
    await flushPromises();
    expect(apiMocks.preview).toHaveBeenCalledTimes(1);
    expect(wrapper.get('[data-testid="research-provider"]').text()).toBe('Yahoo Finance');
    await wrapper.get('[data-testid="research-mode-official"]').trigger('click');
    await wrapper.get('[data-testid="etf-rotation-refresh"]').trigger('click');
    await flushPromises();
    expect(apiMocks.previewStatus).toHaveBeenCalledTimes(2);
    expect(apiMocks.preview).toHaveBeenCalledTimes(1);
    await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
    await flushPromises();
    expect(apiMocks.preview).toHaveBeenCalledTimes(1);
    await wrapper.get('[data-testid="etf-rotation-refresh"]').trigger('click');
    await flushPromises();
    expect(apiMocks.previewStatus).toHaveBeenCalledTimes(3);
    expect(apiMocks.preview).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it.each(['failed', 'incomplete'])('shows %s Preview metadata without downloading rows', async (status) => {
    mockPreview({ ...{ ...rankingPayload('CN', '2026-08-25', snapshot()), status: 'completed', previewTime: '2026-08-25T06:00:00Z', dataAsOf: null, provider: 'yfinance' }, status, warnings: ['预演数据不完整'] });
    const wrapper = mount(ETFRotationPage);
    await flushPromises();
    expect(apiMocks.preview).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="research-preview-reason"]').text()).toContain('预演数据不完整');
    expect(apiMocks.preview).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it('does not invent new buys or open a superseded deep link when preview arrives before the official baseline', async () => {
    const { createMemoryHistory, createRouter } = await import('vue-router');
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/source', component: ETFRotationPage }] });
    await router.push('/source?market=CN&symbol=588000.SH&tradeDate=2026-08-25');
    await router.isReady();
    const sameBuy = rankingPayload('CN', '2026-08-25', snapshot());
    mockPreview({ ...sameBuy, status: 'completed', previewTime: '2026-08-25T06:00:00Z' });
    let finishRanking!: () => void, finishDates!: () => void;
    apiMocks.ranking.mockReturnValueOnce(new Promise(resolve => { finishRanking = () => resolve(sameBuy); }));
    apiMocks.dates.mockReturnValueOnce(new Promise(resolve => {
      finishDates = () => resolve({ market: 'CN', latest: '2026-08-25', items: ['2026-08-25', '2026-08-21'] });
    }));
    const wrapper = mount(ETFRotationPage, { global: { plugins: [router, createPinia()], stubs: { StockDetailDialog: true } } });
    try {
      await flushPromises();
      const switchMode = async (mode: string) => {
        await wrapper.get(`[data-testid="research-mode-${mode}"]`).trigger('click');
        await flushPromises();
      };
      await switchMode('preview');
      expect(wrapper.get('[data-testid="rotation-candidate"]').text()).toContain('科创50ETF');
      expect(wrapper.get('[data-testid="etf-preview-changes"]').text()).toContain('暂不可比较');
      expect(wrapper.find('[data-testid="etf-preview-change-newBuy"]').exists()).toBe(false);
      finishDates();
      finishRanking();
      await flushPromises();
      expect(wrapper.getComponent(StockDetailDialog).props('stock')).toBeNull();
      expect(wrapper.get('[data-testid="etf-preview-changes"]').text()).toContain('暂无相对上次正式收盘的新变化');
      await switchMode('official');
      expect(apiMocks.dates).toHaveBeenCalledOnce();
      await switchMode('preview');
      expect(wrapper.get('[data-testid="etf-preview-changes"]').text()).toContain('暂无相对上次正式收盘的新变化');
      expect(wrapper.find('[data-testid="etf-preview-change-newBuy"]').exists()).toBe(false);
    } finally {
      wrapper.unmount();
    }
  });

  it('opens a dated official source link without switching to Preview', async () => {
    const { createMemoryHistory, createRouter } = await import('vue-router');
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/source', component: ETFRotationPage }] });
    await router.push('/source?market=CN&symbol=588000.SH&tradeDate=2026-08-25');
    await router.isReady();
    const wrapper = mount(ETFRotationPage, { global: { plugins: [router] } });
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenCalledWith('CN', '2026-08-25');
    expect(apiMocks.detail).toHaveBeenCalledWith('588000.SH', 'CN', 60, '2026-08-25');
    expect(apiMocks.preview).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});


it('keeps the ranking table usable when rank history fails', async () => {
  apiMocks.ranking.mockResolvedValue({ market: 'CN', tradeDate: '2026-08-25', items: [snapshot()], warnings: [] });
  apiMocks.dates.mockResolvedValue({ items: ['2026-08-25'] });
  apiMocks.previewStatus.mockResolvedValue(null);
  apiMocks.rankHistory.mockRejectedValue(new Error('history unavailable'));
  const wrapper = mount(ETFRotationPage);
  await flushPromises();
  expect(wrapper.get('[data-testid="etf-rank-history"]').text()).toContain('重试排名历史');
  expect(wrapper.findAll('tr').some(row => row.text().includes('588000.SH'))).toBe(true);
  wrapper.unmount();


});

it.each(['strong', '.font-mono'])('opens market data from ETF identity %s without also opening the research row', async target => {
  vi.clearAllMocks();
  document.body.innerHTML = '';
  const wrapper = mount(ETFRotationPage, { attachTo: document.body });
  await flushPromises();
  await wrapper.get('[data-testid="etf-ranking-row"]').get(target).trigger('click');
  await flushPromises();
  await vi.dynamicImportSettled();
  expect(document.body.querySelector('[role="tab"][data-state="active"]')?.textContent).toBe('行情');
  expect(apiMocks.detail).not.toHaveBeenCalled();
  expect(marketDataApi.dailyBars).toHaveBeenCalled();
  wrapper.unmount();
});
