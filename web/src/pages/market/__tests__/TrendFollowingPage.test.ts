import { setFieldSelect } from '../../../../tests/helpers/fieldSelect';
import { createPinia, setActivePinia } from 'pinia';
import { useMarketStore } from '@/stores/marketStore';
import StockDetailDialog from '@/components/stocks/StockDetailDialog.vue';
import { asRankingSnapshot } from '@/utils/rankingFeatures';
import { exportExcel } from '@/utils/excelExport';
import { marketDataApi } from '@/api/marketData';
import TrendFragilityHistoryChart from '@/components/trend-following/TrendFragilityHistoryChart.vue';
import TrendRankHistoryChart from '@/components/trend-following/TrendRankHistoryChart.vue';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import InstrumentTable from '@/components/market-data/instrument-table/InstrumentTable.vue';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TrendMarket, TrendSnapshot, TrendRankingSnapshot, TrendRankingResponse } from '@/types/trendFollowing';
import { trendIndicatorDescriptions } from '@/components/trend-following/indicatorDescriptions';
import TrendFollowingPage from '../TrendFollowingPage.vue';

vi.mock('@/utils/excelExport', () => ({ exportExcel: vi.fn().mockResolvedValue(undefined) }));

const apiMocks = vi.hoisted(() => ({
  eventStudySummary: vi.fn().mockResolvedValue(null), eventStudyEvents: vi.fn(), transitions: vi.fn(), breadthHistory: vi.fn(), ranking: vi.fn(), candidates: vi.fn(), dates: vi.fn(), detail: vi.fn(), detailHistory: vi.fn(), run: vi.fn(), previewRanking: vi.fn(), previewDetail: vi.fn(), snapshotStatus: vi.fn(), previewStatus: vi.fn(),
}));
vi.mock('@/api/trendFollowing', () => ({ trendFollowingApi: apiMocks }));
// TrendOpportunities uses the shared client directly.
vi.mock('@/api', () => ({ default: { get: vi.fn().mockResolvedValue({ data: { items: [] } }) } }));
vi.mock('vue-echarts', () => ({ default: { props: ['option'], template: '<div data-testid="rank-chart" />' } }));
vi.mock('@/api/marketData', () => ({ marketDataApi: { forwardReturns: vi.fn().mockResolvedValue({ items: [] }), dailyBars: vi.fn().mockResolvedValue({ items: [] }) } }));

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('@/components/app/AppDatePicker.vue', () => ({
  default: {
    inheritAttrs: false, props: ['modelValue', 'label', 'availableDates', 'clearable', 'disabled'],
    emits: ['update:modelValue'],
    template: '<label>{{ label }}<input data-testid="trend-date-input" :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" /></label>',
  },
}));

function unmountPage(wrapper: VueWrapper) {
  // Vue Test Utils clears only the root event history. Child viewport events retain
  // the table DOM and the whole page across mounts, including the 800-row fixtures.
  for (const table of wrapper.findAllComponents(InstrumentTable)) {
    const events = table.emitted('viewport');
    if (events) events.length = 0;
  }
  wrapper.unmount();
}

function snapshot(market: TrendMarket = 'CN'): TrendSnapshot {
  return {
    id: 1, market, tradeDate: '2026-08-28', code: market === 'CN' ? '000001.SZ' : 'AAPL.US',
    name: market === 'CN' ? '平安银行' : 'Apple', universeKey: market === 'CN' ? 'cn_csi300_csi500' : 'us_sp500',
    marketRegime: 'RISK_ON', marketScore: 82, rank: 1, trendScore: 80, rsScore: 78,
    breakoutScore: 76, alphaScore: 79, setup: 'BREAKOUT_20D', state: 'TRENDING',
    referencePrice: 25, atr: .5,



    reasons: ['candidate thresholds passed'],
    trendDurationDays: 12,
    scoreBreakdown: { trend: { weightedR2: 90 }, alpha: { version: 3,
      components: { trend: 80, rs: 78, setup: 76, path: 80 },
      weights: { trend: .4, rs: .25, setup: .15, path: .2 },
      contributions: { trend: 32, rs: 19.5, setup: 11.4, path: 16 }, score: 78.9 } }, generatedAt: '2026-08-28T12:00:00Z',
    features: {
      atrPercent: .02, previousLow10: 24,
      riskSizing: { riskBudgetPct: .01, maxPositionPct: .25, atrMultiple: 2.5,
        atrStopPct: .05, structureStopPct: .04, stopLossPct: .05, stopPrice: 23.75,
        suggestedPositionPct: .20, stopBasis: 'ATR' },
      alphaVersion: 3,
      ma10: 108, ma20: 105, ma10Slope: 0.012, ma20Slope: 0.01, trendCandidate: true,
      rawWeightedSlope: 0.01, weightedSlopePercentile: 95, weightedR2: 0.92,
      return5D: 0.04, return10D: 0.08, return20D: 0.12,
      return10dPercentile: 92, return20dPercentile: 90,
      drawdown20D: -0.03, rs5D: 0.02, rs10D: 0.04, rs20D: 0.05,
      breakout10D: true, breakout20D: true, breakoutDistance: 0.01, volumeRatio: 1.5,
      distanceFromMa20: 0.04, priorCompression: true, compressionBreakout: true, trendResume: false,
    },
  };
}

function rankingSnapshot(market: TrendMarket = 'CN'): TrendRankingSnapshot {
  return { ...snapshot(market), rankChange1D: 5, rankChange3D: -2, rankChange5D: 0 };
}

function ranking(market: TrendMarket): TrendRankingResponse {
  return {
    market, tradeDate: '2026-08-28', universeKey: market === 'CN' ? 'cn_csi300_csi500' : 'us_sp500',
    benchmarkCode: market === 'CN' ? '510300.SH' : 'SPY.US', marketRegime: 'RISK_ON', marketScore: 82,
    universeSize: market === 'CN' ? 800 : 500, dataReadyCount: market === 'CN' ? 790 : 500,
    dataCoverage: market === 'CN' ? 0.9875 : 1, rankableCount: 480, candidateCount: 1,
    warnings: [],
    features: {}, scoreBreakdown: {}, generatedAt: '2026-08-28T12:00:00Z', items: [rankingSnapshot(market)],
    candidates: [snapshot(market)],
    changes: {
      previousTradeDate: '2026-08-27', marketScoreChange: 2.5, breadthScoreChange: 4,
      newCandidates: [], newWeakening: [], newBroken: [], transitions: [], movers: [],
    },
  };
}

function mockPreview(payload: Record<string, unknown> | null) {
  apiMocks.previewRanking.mockResolvedValue(payload ? { ...payload,
    snapshots: (payload.snapshots as TrendSnapshot[] ?? []).map(asRankingSnapshot),
  } : null);
  apiMocks.previewDetail.mockImplementation(async (code: string, market: string, date?: string) => {
    const row = (payload?.snapshots as TrendSnapshot[] ?? []).find(row => row.code === code && (!date || row.tradeDate === date));
    if (!row || payload?.status !== 'completed') throw { response: { status: 404 } };
    return { market, metadata: row, latest: row, history: [], marketContext: payload };
  });
  const rows = payload?.snapshots ?? payload?.items;
  apiMocks.previewStatus.mockResolvedValue(payload ? {
    status: payload.status, market: payload.market, tradeDate: payload.tradeDate,
    previewTime: payload.previewTime, dataAsOf: payload.dataAsOf, provider: payload.provider,
    snapshotCount: Array.isArray(rows) ? rows.length : 0, warnings: payload.warnings ?? [],
  } : null);
}

// Several cases mount the full page with hundreds of 60-column rows; jsdom needs more than
// the default 5s on shared CI runners.
describe('TrendFollowingPage', { timeout: 30_000 }, () => {
  beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
    apiMocks.snapshotStatus.mockImplementation(async () => ({ tradeDate: '2026-08-28', generatedAt: '2026-08-28T12:00:00Z' }));
    apiMocks.transitions.mockResolvedValue({ items: [], warnings: [] });
    apiMocks.breadthHistory.mockResolvedValue({ market: 'CN', dates: [], points: [], officialCount: 0, warnings: [] });
    apiMocks.dates.mockImplementation(async (market: TrendMarket) => ({ market, latest: '2026-08-28', items: ['2026-08-28'] }));
    apiMocks.ranking.mockImplementation(async (market: TrendMarket) => ranking(market));
    apiMocks.candidates.mockImplementation(async (market: TrendMarket) => ({ market, tradeDate: '2026-08-28', summary: ranking(market), items: [snapshot(market)] }));
    apiMocks.detail.mockImplementation(async (_code: string, market: TrendMarket) => ({ market,
      metadata: { market, code: snapshot(market).code, name: snapshot(market).name }, latest: snapshot(market),
      history: [snapshot(market)], marketContext: ranking(market),
    }));
    apiMocks.run.mockResolvedValue({ taskId: 'task-1', status: 'pending', market: 'CN', tradeDate: null });
    mockPreview(null);
  });
  afterEach(() => { document.body.innerHTML = ''; vi.clearAllMocks(); });

  it.each(['official', 'preview'] as const)('scopes the period selector and run action to analysis in %s mode', async (mode) => {
    mockPreview({ ...ranking('CN'), status: 'completed',
      previewTime: '2026-08-28T10:00:00Z', snapshots: [snapshot()] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    await wrapper.get(`[data-testid="research-mode-${mode}"]`).trigger('click');
    await flushPromises();

    const toolbar = wrapper.get('.research-toolbar');
    const periods = wrapper.get('[data-testid="trend-period"]');
    expect(toolbar.find('[data-testid="trend-period"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="trend-analysis"]').element.contains(periods.element)).toBe(true);
    expect(toolbar.classes()).toContain('flex-wrap');
    expect(periods.classes()).toEqual(expect.arrayContaining(['shrink-0', 'flex-nowrap!']));
    expect(periods.findAll('button').map(button => button.text())).toEqual(['10日', '20日', '40日']);
    expect(toolbar.find('[data-testid="trend-market"]').exists()).toBe(false);
    expect(toolbar.find('[data-testid="trend-refresh"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="trend-analysis-controls"]').find('[data-testid="trend-run-latest"]').exists()).toBe(mode === 'official');
    expect(toolbar.find('[data-testid="trend-date-input"]').exists()).toBe(mode === 'official');
    expect(toolbar.find('[data-testid="trend-date-readonly"]').exists()).toBe(mode === 'preview');
    unmountPage(wrapper);
  });

  it('waits for shared preview context before accepting a period change on entry and market switches', async () => {
    mockPreview({ ...ranking('CN'), status: 'completed', tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:00:00Z', snapshots: [snapshot()] });
    const { routeLocationKey } = await import('vue-router');
    const wrapper = mount(TrendFollowingPage, { global: {
      plugins: [createPinia()], provide: { [routeLocationKey as symbol]: { query: {} } },
    } });
    const period20 = () => wrapper.get('[data-testid="trend-period"]').findAll('button')[1]!;
    try {
      expect(period20().attributes('disabled')).toBeDefined();
      await flushPromises();
      expect(wrapper.find('[data-testid="trend-date-readonly"]').exists()).toBe(true);
      const us = { ...ranking('US'), status: 'completed', tradeDate: '2026-09-11',
        previewTime: '2026-09-11T18:00:00Z', snapshots: [snapshot('US')] };
      mockPreview(us);
      let finish!: () => void;
      apiMocks.previewStatus.mockReturnValueOnce(new Promise(resolve => { finish = () => resolve(us); }));
      useMarketStore().market = 'US';
      await flushPromises();
      expect(wrapper.find('[data-testid="trend-date-input"]').exists()).toBe(true);
      expect(period20().attributes('disabled')).toBeDefined();
      await period20().trigger('click');
      expect(apiMocks.previewStatus).toHaveBeenCalledTimes(2);
      finish();
      await flushPromises();
      expect(wrapper.get('[data-testid="trend-date-readonly"]').text()).toContain('2026-09-11');
      expect(period20().attributes('disabled')).toBeUndefined();
      await period20().trigger('click');
      await flushPromises();
      expect(apiMocks.previewRanking).toHaveBeenLastCalledWith('US', 20);
      expect(wrapper.get('[data-testid="research-mode-preview"]').attributes('disabled')).toBeUndefined();
    } finally {
      unmountPage(wrapper);
    }
  });

  it('keeps the historical opportunity context mounted when only the trend period changes', async () => {
    apiMocks.ranking.mockImplementation(async (market, day) => ({ ...ranking(market), tradeDate: day || '2026-08-28' }));
    const wrapper = mount(TrendFollowingPage, { global: { stubs: { TrendOpportunities: {
      name: 'TrendOpportunities', props: ['market', 'tradeDate', 'mode', 'refreshKey'], template: '<div data-testid="opportunity-stub" />',
    } } } });
    await flushPromises();
    await wrapper.get('[data-testid="trend-date-input"]').setValue('2026-08-27');
    await flushPromises();
    const opportunities = wrapper.getComponent({ name: 'TrendOpportunities' });
    const instance = opportunities.vm;
    const before = opportunities.props();
    await wrapper.get('[data-testid="trend-period"]').findAll('button')[1]!.trigger('click');
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenLastCalledWith('CN', '2026-08-27', 20);
    expect(wrapper.getComponent({ name: 'TrendOpportunities' }).vm).toBe(instance);
    expect(opportunities.props()).toEqual(before);
    expect(wrapper.get('[data-testid="trend-date-input"]').element).toHaveProperty('value', '2026-08-27');
    unmountPage(wrapper);
  });

  it.each(['missing', 'previous day'])('keeps shared Preview and opportunities when a selected period has a %s preview', async scenario => {
    mockPreview({ ...ranking('CN'), status: 'completed', tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:00:00Z', snapshots: [snapshot()] });
    const wrapper = mount(TrendFollowingPage, { global: { stubs: { TrendOpportunities: {
      name: 'TrendOpportunities', props: ['market', 'tradeDate', 'mode', 'refreshKey'], template: '<div />',
    } } } });
    await flushPromises();
    const opportunities = wrapper.getComponent({ name: 'TrendOpportunities' });
    const before = opportunities.props();
    expect(before.mode).toBe('preview');
    expect(before.tradeDate).toBe('2026-09-10');
    apiMocks.previewRanking.mockResolvedValueOnce(scenario === 'missing' ? null : {
      ...ranking('CN'), status: 'completed', tradeDate: '2026-09-09', previewTime: '2026-09-09T06:30:00Z',
      snapshots: [{ ...rankingSnapshot(), name: '过期预演标的' }],
    });
    await wrapper.get('[data-testid="trend-period"]').findAll('button')[1]!.trigger('click');
    await flushPromises();
    expect(apiMocks.previewRanking).toHaveBeenLastCalledWith('CN', 20);
    expect(apiMocks.ranking).not.toHaveBeenCalled();
    expect(opportunities.props()).toEqual(before);
    expect(wrapper.get('[data-testid="trend-date-readonly"]').text()).toContain('2026-09-10');
    expect(wrapper.get('[data-testid="research-mode-preview"]').attributes('disabled')).toBeUndefined();
    expect(wrapper.get('[data-testid="research-data-mode-badge"]').text()).toContain('盘中预演不可用');
    expect(wrapper.text()).not.toContain('过期预演标的');
    expect(wrapper.find('[data-testid="trend-summary"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="trend-row"]').exists()).toBe(false);
    await wrapper.get('[data-testid="trend-period"]').findAll('button')[0]!.trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('平安银行');
    expect(opportunities.props()).toEqual(before);
    unmountPage(wrapper);
  });

  it('never requests removed tables even when their endpoints would time out', async () => {
    const timeout = { response: { status: 504, data: { detail: 'upstream timeout' } } };
    apiMocks.eventStudySummary.mockRejectedValue(timeout);
    apiMocks.eventStudyEvents.mockRejectedValue(timeout);
    apiMocks.transitions.mockRejectedValue(timeout);
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    await wrapper.get('[data-testid="trend-refresh"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-testid="trend-period"]').findAll('button')[2]!.trigger('click');
    await flushPromises();
    expect(apiMocks.eventStudySummary).not.toHaveBeenCalled();
    expect(apiMocks.eventStudyEvents).not.toHaveBeenCalled();
    expect(apiMocks.transitions).not.toHaveBeenCalled();
    expect(wrapper.text()).not.toMatch(/历史策略研究|趋势状态变更|连接上游服务超时/);
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(1);
    expect(wrapper.find('[data-testid="trend-opportunities"]').exists()).toBe(true);
    unmountPage(wrapper);
  });

  it('selects a newer preview from metadata without downloading official ranking', async () => {
    mockPreview({ ...ranking('CN'), status: 'completed', tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:00:00Z', snapshots: [{ ...snapshot(), tradeDate: '2026-09-10' }] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(apiMocks.ranking).not.toHaveBeenCalled();
    expect(apiMocks.previewRanking).toHaveBeenCalledOnce();
    expect(marketDataApi.forwardReturns).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('平安银行');
    await wrapper.get('[data-testid="research-mode-official"]').trigger('click');
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenCalledOnce();
    expect(wrapper.get('[data-testid="trend-date-input"]').element).toHaveProperty('value', '2026-08-28');
    unmountPage(wrapper);
  });

  it.each(['success', 'failure'])('keeps preview visible after a superseded official %s', async outcome => {
    mockPreview({ ...ranking('CN'), status: 'completed', tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:00:00Z', snapshots: [{ ...snapshot(), tradeDate: '2026-09-10', name: '预演标的' }] });
    let finish!: () => void;
    apiMocks.ranking.mockImplementationOnce(() => new Promise((resolve, reject) => {
      finish = () => outcome === 'success' ? resolve(ranking('CN')) : reject(new Error('过期正式请求失败'));
    }));
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    const switchMode = async (mode: string) => {
      await wrapper.get(`[data-testid="research-mode-${mode}"]`).trigger('click');
      await flushPromises();
    };
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('预演标的');
    await switchMode('official');
    expect(wrapper.find('[data-testid="trend-row"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="research-trade-date"]').text()).not.toContain('2026-09-10');
    await switchMode('preview');
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('预演标的');
    finish();
    await flushPromises();
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('预演标的');
    expect(wrapper.text()).not.toContain('过期正式请求失败');
    expect(wrapper.get('[data-testid="research-trade-date"]').text()).toContain('2026-09-10');
    await switchMode('official');
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('平安银行');
    await switchMode('preview');
    await switchMode('official');
    expect(apiMocks.ranking).toHaveBeenCalledTimes(2);
    expect(apiMocks.previewRanking).toHaveBeenCalledOnce();
    unmountPage(wrapper);
  });

  it('keeps the newest request loading when an earlier official request finishes', async () => {
    mockPreview({ ...ranking('CN'), status: 'completed', tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:00:00Z', snapshots: [snapshot()] });
    const pending: (() => void)[] = [];
    apiMocks.ranking.mockImplementation(() => new Promise(resolve => {
      pending.push(() => resolve(ranking('CN')));
    }));
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    for (const mode of ['official', 'preview', 'official']) {
      await wrapper.get(`[data-testid="research-mode-${mode}"]`).trigger('click');
      await flushPromises();
    }
    expect(pending).toHaveLength(2);
    pending[0]!();
    await flushPromises();
    expect(wrapper.find('[data-slot="skeleton"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="trend-row"]').exists()).toBe(false);
    pending[1]!();
    await flushPromises();
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('平安银行');
    unmountPage(wrapper);
  });

  it('falls back to official loading if mode metadata fails without hiding usable data', async () => {
    apiMocks.snapshotStatus.mockRejectedValueOnce(new Error('metadata unavailable'));
    mockPreview({ ...ranking('CN'), status: 'completed', tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:00:00Z', snapshots: [snapshot()] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenCalledOnce();
    expect(apiMocks.previewRanking).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('平安银行');
    unmountPage(wrapper);
  });

  it('shows preview when no official snapshot exists', async () => {
    apiMocks.snapshotStatus.mockResolvedValueOnce(null);
    mockPreview({ ...ranking('CN'), status: 'completed', previewTime: '2026-08-28T10:00:00Z', snapshots: [snapshot()] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(apiMocks.ranking).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('平安银行');
    unmountPage(wrapper);
  });

  it('switches complete strategy periods, ignores stale rankings, and carries the period into detail', async () => {
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenCalledWith('CN', undefined, 10);
    let resolve20!: (value: TrendRankingResponse) => void;
    apiMocks.ranking.mockImplementationOnce(() => new Promise(resolve => { resolve20 = resolve; }));
    const select = (label: string) => wrapper.get('[data-testid="trend-period"]').findAll('button').find(b => b.text() === label)!;
    await select('20日').trigger('click');
    await flushPromises();
    const forty = { ...ranking('CN'), items: [{ ...rankingSnapshot(), code: 'FORTY.US', name: 'Forty' }] };
    apiMocks.ranking.mockResolvedValueOnce(forty);
    await select('40日').trigger('click');
    await flushPromises();
    resolve20({ ...ranking('CN'), items: [{ ...rankingSnapshot(), code: 'TWENTY.US', name: 'Twenty' }] });
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenLastCalledWith('CN', '2026-08-28', 40);
    expect(apiMocks.previewStatus).toHaveBeenLastCalledWith('CN', 10);
    expect(wrapper.get('[data-testid="trend-row"]').attributes('data-code')).toBe('FORTY.US');
    expect(wrapper.text()).toContain('MA40');
    expect(wrapper.text()).not.toContain('15D');
    expect(select('40日').attributes('aria-pressed')).toBe('true');
    await wrapper.get('[data-testid="trend-row"]').get('[data-testid="row-research"]').trigger('click');
    await flushPromises();
    await vi.waitFor(() => expect(apiMocks.detail).toHaveBeenLastCalledWith('FORTY.US', 'CN', 60, '2026-08-28', 40));
    unmountPage(wrapper);
  });

  it('renders all sections once with independent filters, search, sorting and shared drawer', async () => {
    const rows = [0, 1].map(i => ({ ...rankingSnapshot(), code: `TEST${i}.US`, name: `Stock ${i}`,
      state: i === 0 ? 'TRENDING' as const : 'WEAKENING' as const,
      features: { ...rankingSnapshot().features, boxState: i === 0 ? 'BOX_READY' : 'BOX_BREAKOUT',
        boxQuality: 90 - i, mrState: i === 0 ? 'MR_OVERSOLD' : 'MR_REBOUND', mrQuality: 80 + i } }));
    apiMocks.ranking.mockResolvedValue({ ...ranking('CN'), items: rows });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    for (const kind of ['trend', 'box', 'mr']) expect(wrapper.findAll(`[data-testid="${kind}-section"]`)).toHaveLength(1);
    expect(wrapper.findAll('[data-testid="trend-summary"]')).toHaveLength(1);
    expect(wrapper.find('[data-testid="trend-view-tabs"]').exists()).toBe(false);
    const codes = (kind: string) => wrapper.findAll(`[data-testid="${kind}-row"]`).map(r => r.attributes('data-code'));
    expect(codes('trend')).toEqual(['TEST0.US', 'TEST1.US']);
    expect(codes('box')).toEqual(['TEST1.US', 'TEST0.US']);
    expect(codes('mr')).toEqual(['TEST1.US', 'TEST0.US']);
    await wrapper.get('[data-testid="box-section"]').findAll('th button').find(b => b.text() === '箱体质量')!.trigger('click');
    expect(codes('box')).toEqual(['TEST0.US', 'TEST1.US']);
    expect(codes('trend')).toEqual(['TEST0.US', 'TEST1.US']);
    expect(codes('mr')).toEqual(['TEST1.US', 'TEST0.US']);
    await wrapper.get('[data-testid="trend-ranking-search"]').setValue('TEST0');
    expect(codes('trend')).toEqual(['TEST0.US']);
    expect(codes('box')).toHaveLength(2);
    expect(codes('mr')).toHaveLength(2);
    await wrapper.get('[data-testid="mr-state-filter"]').findAll('button').find(b => b.text() === '反弹确认')!.trigger('click');
    expect(codes('mr')).toEqual(['TEST1.US']);
    expect(codes('box')).toHaveLength(2);
    await wrapper.get('[data-testid="box-ranking-search"]').setValue('TEST1');
    expect(codes('trend')).toEqual(['TEST0.US']);
    for (const kind of ['trend', 'box', 'mr']) {
      await wrapper.get(`[data-testid="${kind}-row"]`).get('[data-testid="row-research"]').trigger('click');
      await flushPromises();
      expect(document.body.querySelectorAll('[data-testid="trend-detail"]')).toHaveLength(1);
      document.body.querySelector<HTMLElement>('[data-slot="dialog-close"]')?.click();
      await flushPromises();
    }
    expect(apiMocks.detail).toHaveBeenCalledTimes(3);
    unmountPage(wrapper);
  });

  it.each(['official', 'preview'] as const)('searches all snapshot stocks in Box/MR defaults in %s mode', async mode => {
    const rows: TrendRankingSnapshot[] = [
      { ...rankingSnapshot(), code: 'READY.US', name: '机会股票', features: { boxState: 'BOX_READY', mrState: 'MR_OVERSOLD' } },
      { ...rankingSnapshot(), code: 'FORMING.US', name: '形成股票', features: { boxState: 'BOX_FORMING', mrState: 'MR_NONE' } },
      { ...rankingSnapshot(), code: 'NONE.US', name: '普通股票', features: { boxState: 'NONE', mrState: 'MR_NONE' } },
      { ...rankingSnapshot(), code: 'OLD.US', name: '历史股票', features: {} },
    ];
    apiMocks.ranking.mockResolvedValue({ ...ranking('CN'), items: rows });
    if (mode === 'preview') mockPreview({ ...ranking('CN'), status: 'completed',
      previewTime: '2026-08-28T10:00:00Z', snapshots: rows.map(row => ({ ...snapshot(), ...row })) });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    if (mode === 'preview') {
      await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
      await flushPromises();
    }
    const codes = (kind: string) => wrapper.findAll(`[data-testid="${kind}-row"]`).map(row => row.attributes('data-code'));
    for (const kind of ['box', 'mr']) {
      const search = wrapper.get(`[data-testid="${kind}-ranking-search"]`);
      expect(codes(kind)).toEqual(['READY.US']);
      for (const [query, code] of [[' forming ', 'FORMING.US'], ['普通', 'NONE.US'], ['old.us', 'OLD.US']]) {
        await search.setValue(query);
        expect(codes(kind)).toEqual([code]);
        expect(wrapper.get(`[data-testid="${kind}-search-scope"]`).text()).toContain('正在搜索当前快照全部股票');
        expect(wrapper.get(`[data-testid="${kind}-state-filter"]`).text()).toContain('全部股票');
        if (code === 'NONE.US') expect(wrapper.get(`[data-testid="${kind}-row"]`).text()).toContain(kind === 'box' ? '无结构机会' : '无超跌机会');
        if (code === 'OLD.US') expect(wrapper.get(`[data-testid="${kind}-row"]`).get(`[data-column="${kind === 'box' ? 'boxState' : 'mrState'}"]`).text()).toBe('—');
        expect(codes('trend')).toHaveLength(4);
        expect(codes(kind === 'box' ? 'mr' : 'box')).toEqual(['READY.US']);
      }
      await search.setValue('missing');
      expect(codes(kind)).toEqual([]);
      expect(wrapper.get(`[data-testid="${kind}-section"]`).text()).toContain('没有匹配的股票');
      await search.setValue('   ');
      expect(codes(kind)).toEqual(['READY.US']);
      expect(wrapper.get(`[data-testid="${kind}-search-scope"]`).text()).not.toContain('正在搜索');
      await search.setValue('');
    }
    unmountPage(wrapper);
  });

  it('keeps explicit Box/MR state filters effective during search', async () => {
    apiMocks.ranking.mockResolvedValue({ ...ranking('CN'), items: [
      { ...rankingSnapshot(), code: 'READY.US', features: { boxState: 'BOX_READY', mrState: 'MR_OVERSOLD' } },
      { ...rankingSnapshot(), code: 'NONE.US', features: { boxState: 'NONE', mrState: 'MR_NONE' } },
    ] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    for (const [kind, label, defaultLabel] of [['box', '待突破', '全部机会'], ['mr', '超跌观察', '全部超跌机会']]) {
      const filters = wrapper.get(`[data-testid="${kind}-state-filter"]`);
      await filters.findAll('button').find(button => button.text() === label)!.trigger('click');
      const search = wrapper.get(`[data-testid="${kind}-ranking-search"]`);
      await search.setValue('none');
      expect(wrapper.findAll(`[data-testid="${kind}-row"]`)).toHaveLength(0);
      await search.setValue('ready');
      expect(wrapper.get(`[data-testid="${kind}-row"]`).attributes('data-code')).toBe('READY.US');
      await search.setValue('none');
      await filters.findAll('button').find(button => button.text() === defaultLabel)!.trigger('click');
      expect(wrapper.get(`[data-testid="${kind}-row"]`).attributes('data-code')).toBe('NONE.US');
    }
    unmountPage(wrapper);
  });

  it('shows independent MR rows and keeps Preview out of Event Study', async () => {
    const latest = snapshot();
    latest.features = { ...latest.features, mrState: 'MR_REBOUND', mrQuality: 80, rsi14: 25, distanceFromMa20Atr: -2 };
    apiMocks.ranking.mockResolvedValue({ ...ranking('CN'), items: [{ ...rankingSnapshot(), features: latest.features },
      { ...rankingSnapshot(), code: 'OLD.US', name: 'Old', features: {} }] });
    mockPreview({ ...ranking('CN'), status: 'completed', previewTime: '2026-08-28T10:00:00Z', snapshots: [latest] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(wrapper.findAll('[data-testid="mr-row"]')).toHaveLength(1);
    expect(wrapper.get('[data-testid="mr-row"]').text()).toContain('反弹确认');
    await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="mr-row"]').text()).toContain('反弹确认');
    expect(wrapper.find('#section-study').exists()).toBe(false);
    expect(apiMocks.eventStudySummary).not.toHaveBeenCalled();
    expect(apiMocks.transitions).not.toHaveBeenCalled();
    expect(apiMocks.eventStudyEvents).not.toHaveBeenCalled();
    unmountPage(wrapper);
  });

  it('switches Box opportunities, sorts quality, filters forming, and reuses detail', async () => {
    const states = ['BOX_READY', 'BOX_BREAKOUT', 'BOX_READY', 'BOX_FORMING', 'NONE', undefined] as const;
    const rows = states.map((boxState, i) => ({ ...rankingSnapshot(), code: `BOX${i}.US`, name: `Box ${i}`,
      alphaScore: 100 - i, features: { boxState, boxQuality: [95, 75, 80, 90, 0, undefined][i],
        boxWindowDays: 30, boxWidthPct: .084, distanceToBoxHighPct: .012, boxUpperTouches: 3 } }));
    apiMocks.ranking.mockResolvedValue({ ...ranking('CN'), items: rows });
    const latest = snapshot();
    latest.features = { ...latest.features, ...rows[1]!.features, boxHigh: 105, boxLow: 97 };
    apiMocks.detail.mockResolvedValue({ metadata: latest, latest, history: [], market: 'CN' });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(6);
    const codes = () => wrapper.findAll('[data-testid="box-row"]').map(row => row.text().match(/BOX\d.US/)?.[0]);
    expect(codes()).toEqual(['BOX1.US', 'BOX0.US', 'BOX2.US']);
    expect(wrapper.text()).toContain('刚突破');
    expect(wrapper.text()).toContain('待突破');
    expect(wrapper.text()).toContain('30d');
    expect(wrapper.text()).toContain('8.4%');
    expect(wrapper.text()).toContain('-1.2%');
    const qualityHeader = wrapper.findAll('th').find(header => header.text().includes('箱体质量'))!;
    await qualityHeader.get('button').trigger('click');
    expect(codes()).toEqual(['BOX0.US', 'BOX2.US', 'BOX1.US']);
    await wrapper.get('[data-testid="box-row"]').get('[data-testid="row-research"]').trigger('click');
    await flushPromises();
    expect(document.body.querySelector('[data-testid="trend-box-structure"]')?.textContent).toContain('Box Structure');
    expect(apiMocks.detail).toHaveBeenCalled();
    const forming = wrapper.get('[data-testid="box-state-filter"]').findAll('button').find(b => b.text() === '形成中')!;
    await forming.trigger('click');
    expect(codes()).toEqual(['BOX3.US']);
    expect(wrapper.get('[data-testid="box-row"]').text()).toContain('整理中');
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(6);
    expect(wrapper.findAll('th').some(th => th.text().includes('Alpha 排名'))).toBe(true);
    unmountPage(wrapper);
  });

  it('sorts and exports the displayed distance above the box high, with missing values last', async () => {
    const items = [.02, 0, null, -.01].map((distanceToBoxHighPct, i) => ({
      ...rankingSnapshot(), code: `BOX${i}.US`, features: { boxState: 'BOX_READY', distanceToBoxHighPct },
    }));
    apiMocks.ranking.mockResolvedValueOnce({ ...ranking('CN'), items });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    const header = wrapper.get('[data-testid="box-section"]').findAll('th button').find(b => b.text() === '距箱顶')!;
    const distances = () => wrapper.findAll('[data-testid="box-row"]').map(row => row.get('[data-column="distanceToBoxHighPct"]').text());
    await header.trigger('click');
    expect(distances()).toEqual(['1.0%', '0.0%', '-2.0%', '—']);
    await header.trigger('click');
    expect(distances()).toEqual(['-2.0%', '0.0%', '1.0%', '—']);
    await wrapper.get('[data-testid="box-export-excel"]').trigger('click');
    await flushPromises();
    const [, , columns, rows] = vi.mocked(exportExcel).mock.calls.at(-1)!;
    const column = columns.findIndex(c => c.label === '距箱顶');
    expect(rows.map(row => row[column])).toEqual([-.02, 0, .01, null]);
    unmountPage(wrapper);
  });

  it('renders Box Preview through the same adapter and drawer with provisional volume', async () => {
    const latest = snapshot();
    latest.features = { ...latest.features, boxState: 'BOX_BREAKOUT', boxQuality: 88,
      boxWindowDays: 40, boxBreakoutDistanceAtr: .45, volumeProvisional: true };
    mockPreview({ ...ranking('CN'), status: 'completed', tradeDate: '2026-08-28',
      previewTime: '2026-08-28T10:00:00Z', snapshots: [latest] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="box-row"]').text()).toContain('刚突破');
    expect(wrapper.get('[data-testid="box-row"]').text()).toContain('+0.45 ATR');
    expect(wrapper.get('[data-testid="box-row"]').text()).toContain('盘中估算 —');
    await wrapper.get('[data-testid="box-row"]').get('[data-testid="row-research"]').trigger('click');
    await flushPromises();
    await vi.waitFor(() => expect(document.body.querySelector('[data-testid="trend-box-structure"]')?.textContent).toContain('88.0'));
    expect(apiMocks.detail).not.toHaveBeenCalled();
    unmountPage(wrapper);
  });

  it('keeps old snapshots usable and shows missing Box detail as dashes', async () => {
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    await wrapper.get('[data-testid="trend-row"]').get('[data-testid="row-research"]').trigger('click');
    await flushPromises();
    const section = document.body.querySelector('[data-testid="trend-box-structure"]')!;
    expect(section.textContent).toContain('—');
    expect(section.textContent).not.toContain('NaN');
    expect(wrapper.findAll('[data-testid="box-row"]')).toHaveLength(0);
    unmountPage(wrapper);
  });

  it.each(['WATCHING', 'WEAKENING', 'BROKEN'] as const)('shows risk sizing independently of %s and NONE Entry', async state => {
    const latest = { ...snapshot(), state, entryType: 'NONE' };
    apiMocks.detail.mockResolvedValueOnce({ metadata: latest, latest, history: [], market: 'CN' });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    await wrapper.get('[data-testid="trend-row"]').get('[data-testid="row-research"]').trigger('click');
    await flushPromises();
    const card = document.body.querySelector('[data-testid="trend-risk-sizing"]')!;
    for (const text of ['建议仓位', '20.0%', '建议止损', '-5.0%', '止损价格', '23.75', '账户风险预算', '1.0%', 'ATR 主导', '当前无有效 Entry']) {
      expect(card.textContent).toContain(text);
    }
    unmountPage(wrapper);
  });

  it.each([null, undefined])('handles old or unavailable risk sizing: %s', async riskSizing => {
    const latest = snapshot();
    latest.features.riskSizing = riskSizing;
    apiMocks.detail.mockResolvedValueOnce({ metadata: latest, latest, history: [], market: 'CN' });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    await wrapper.get('[data-testid="trend-row"]').get('[data-testid="row-research"]').trigger('click');
    await flushPromises();
    expect(document.body.querySelector('[data-testid="trend-risk-sizing"]')!.textContent).toContain('此快照暂无风险建议');
    unmountPage(wrapper);
  });

  it('exports loaded ranking values without requesting data and recovers from export failure', async () => {
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    const requests = apiMocks.ranking.mock.calls.length;
    await wrapper.get('[data-testid="trend-export-excel"]').trigger('click');
    await flushPromises();
    const [file, , columns, rows] = vi.mocked(exportExcel).mock.calls.at(-1)!;
    expect(file).toContain('2026-08-28_official.xlsx');
    expect(columns.map(column => column.label)).toContain('代码');
    expect(rows.length).toBeGreaterThan(0);
    expect(rows[0]).toHaveLength(columns.length);
    expect(apiMocks.ranking).toHaveBeenCalledTimes(requests);
    vi.mocked(exportExcel).mockRejectedValueOnce(new Error('download failed'));
    await wrapper.get('[data-testid="trend-export-excel"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="trend-export-excel"]').attributes('disabled')).toBeUndefined();
    unmountPage(wrapper);
  });

  it.each([true, false])('exports volume with provisional=%s without mislabeling intraday volume', async (provisional) => {
    apiMocks.ranking.mockResolvedValueOnce({ ...ranking('CN'), items: [{
      ...rankingSnapshot(), features: { ...rankingSnapshot().features,
        alphaVersion: 3, volumeProvisional: provisional, volumeRatio: provisional ? .3 : 1.2,
        rawVolumeRatio: provisional ? .3 : 1.2, projectedVolumeRatio: null },
    }] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('V3');
    await wrapper.get('[data-testid="trend-export-excel"]').trigger('click');
    await flushPromises();
    const [, , columns, rows] = vi.mocked(exportExcel).mock.calls.at(-1)!;
    const volumeIndex = columns.findIndex(column => column.label === 'Volume Ratio');
    const versionIndex = columns.findIndex(column => column.label === 'Alpha 版本');
    expect(volumeIndex).toBeGreaterThan(-1);
    expect(rows[0]![volumeIndex]).toBe(provisional ? null : 1.2);
    expect(rows[0]![versionIndex]).toBe('V3');
    unmountPage(wrapper);
  });

  it('keeps scoring groups separate from explain signals and blanks missing V3 qualities', async () => {
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(wrapper.text()).toContain('Signals / Explain');
    expect(wrapper.text()).toContain('R² Quality');
    expect(wrapper.text()).toContain('Trend Contribution');
    expect(wrapper.get('[data-column="r2Quality"]').text()).toBe('—');
    expect(wrapper.get('[data-column="alphaTrendContribution"]').text()).toBe('—');
    expect(wrapper.get('[data-column="priorCompression"]').text()).toBe('是');
    expect(wrapper.get('[data-column="signedEfficiencyRatio10D"]').text()).toBe('—');
    unmountPage(wrapper);
  });

  it('shows entry timing, keeps Alpha default order and sorts Entry independently', async () => {
    apiMocks.ranking.mockResolvedValueOnce({
      ...ranking('CN'), items: [
        { ...rankingSnapshot(), code: 'A.US', rank: 1, entryScore: 20, entryType: 'BREAKOUT', features: { atrPercent: .03, closeLocationValue: .9 } },
        { ...rankingSnapshot(), code: 'B.US', rank: 2, entryScore: 90, entryType: 'PULLBACK_RESUME', features: { volumeProvisional: true, volumeRatio: .1, volumeQuality: 50 } },
      ],
    });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(wrapper.findAll('[data-testid="trend-row"]')[0]!.attributes('data-code')).toBe('A.US');
    expect(wrapper.get('[data-code="A.US"] [data-column="atrPercent"]').text()).toBe('3.0%');
    expect(wrapper.get('[data-code="B.US"] [data-column="volumeRatio"]').text()).toContain('盘中估算');
    expect(wrapper.find('[data-column="trendQuality"]').exists()).toBe(false);
    const header = wrapper.findAll('button').find(button => button.text().includes('买点质量分'))!;
    await header.trigger('click');
    expect(wrapper.findAll('[data-testid="trend-row"]')[0]!.attributes('data-code')).toBe('B.US');
    unmountPage(wrapper);
  });

  it('shows em dashes for null ranking scalars and keeps them last in both sort directions', async () => {
    const high = { ...rankingSnapshot(), code: 'HIGH.US', name: 'High', rank: 1, trendScore: 90, rsScore: 80, atr: 3, referencePrice: 120, state: 'TRENDING' as const };
    const low = { ...rankingSnapshot(), code: 'LOW.US', name: 'Low', rank: 2, trendScore: 10, rsScore: 20, atr: 1, referencePrice: 80, state: 'CANDIDATE' as const };
    const missing = {
      ...rankingSnapshot(), code: 'MISSING.US', name: 'Missing', rank: 3,
      features: { ...rankingSnapshot().features, atrPercent: null },
      trendScore: null, rsScore: null, breakoutScore: null, atr: null, referencePrice: null, state: null, setup: null,
    };
    apiMocks.ranking.mockResolvedValueOnce({ ...ranking('CN'), items: [missing, low, high] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    const missingRow = wrapper.findAll('[data-testid="trend-row"]').find(row => row.text().includes('MISSING.US'))!;
    expect(missingRow.get('[data-column="trendScore"]').text()).toBe('—');
    expect(missingRow.get('[data-column="rsScore"]').text()).toBe('—');
    expect(missingRow.get('[data-column="atrPercent"]').text()).toBe('—');
    expect(missingRow.get('[data-column="referencePrice"]').text()).toBe('—');
    expect(missingRow.get('[data-column="state"]').text()).toBe('等待数据');
    expect(missingRow.text()).not.toContain('无明显趋势');
    const order = () => wrapper.findAll('[data-testid="trend-row"]').map(row => row.findAll('td')[1]!.find('.font-mono').text());
    const click = async (label: string) => {
      await wrapper.findAll('th button').find(button => button.text() === label)!.trigger('click');
    };
    await click('趋势得分');
    expect(order()).toEqual(['HIGH.US', 'LOW.US', 'MISSING.US']);
    await click('趋势得分');
    expect(order()).toEqual(['LOW.US', 'HIGH.US', 'MISSING.US']);
    await click('相对强弱');
    expect(order()).toEqual(['HIGH.US', 'LOW.US', 'MISSING.US']);
    await click('相对强弱');
    expect(order()).toEqual(['LOW.US', 'HIGH.US', 'MISSING.US']);
    unmountPage(wrapper);
  });

  it('toggles the ranking chart with Enter and Space and retains row focus', async () => {
    const wrapper = mount(TrendFollowingPage, { attachTo: document.body });
    await flushPromises();
    const row = wrapper.get('[data-testid="trend-row"]');
    (row.element as HTMLElement).focus();
    await row.trigger('keydown', { key: 'Enter' });
    expect(row.attributes('aria-expanded')).toBe('true');
    expect(wrapper.find('[data-testid="instrument-chart-row"]').exists()).toBe(true);
    await row.trigger('keydown', { key: ' ' });
    expect(row.attributes('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(row.element);
    unmountPage(wrapper);
  });

  it.each([
    ['pathScore', '路径得分'], ['setupScore', '形态得分'], ['r2Quality', 'R² Quality'],
    ['concentrationQuality', 'Concentration Quality'], ['breakoutQuality', 'Breakout Quality'],
    ['alphaTrendContribution', 'Trend Contribution'], ['weightedSlopePercentile', 'Slope Percentile 10D'],
    ['rs10DQuality', 'RS 5D Quality'], ['drawdownQuality', 'Drawdown Quality'], ['trendCandidate', 'Trend Candidate'],
  ])('sorts all rows by %s without requesting detail', async (key, label) => {
    const items: TrendRankingSnapshot[] = Array.from({ length: 800 }, (_, index) => ({
      ...rankingSnapshot(), code: `V3${index}`, rank: index + 1,
      features: { ...rankingSnapshot().features, alphaVersion: 3,
        [key]: key === 'trendCandidate' ? index === 799 : key === 'drawdown20D' ? -index / 800 : index / 800 },
    }));
    items.push({ ...rankingSnapshot(), code: 'MISSING', rank: 801, features: {} });
    apiMocks.ranking.mockResolvedValueOnce({ ...ranking('CN'), items });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    const header = wrapper.findAll('th button').find(button => button.text() === label)!;
    const highFirst = key === 'trendCandidate' ? 'V30' : 'V3799';
    const lowFirst = key === 'trendCandidate' ? 'V3799' : 'V30';
    await header.trigger('click');
    const first = () => wrapper.findAll('[data-testid="trend-row"]')[0]!;
    expect(first().text()).toContain(highFirst);
    expect(wrapper.findAll('[data-testid="trend-row"]').length).toBeLessThan(40);
    await header.trigger('click');
    expect(first().text()).toContain(lowFirst);
    expect(wrapper.findAll('[data-testid="trend-row"]').map(row => row.text()).join()).not.toContain('MISSING');
    expect(apiMocks.detail).not.toHaveBeenCalled();
    unmountPage(wrapper);
  });

  it('shows V3 path explanation and contributions in the drawer', async () => {
    const latest = snapshot();
    latest.scoreBreakdown = { alpha: { version: 3,
      components: { trend: 80, rs: 70, setup: 60, path: 90 },
      weights: { trend: .4, rs: .25, setup: .15, path: .2 },
      contributions: { trend: 32, rs: 17.5, setup: 9, path: 18 }, score: 76.5 } };
    latest.features = { ...latest.features, alphaVersion: 3, pathScore: 95.03, setupScore: 79.75,
      positiveReturnConcentration: .2857, atrExpansionRatio: 1.06, downsideControlQuality: 75.15,
      downsideUpsideRatio: .2857 };
    apiMocks.detail.mockResolvedValueOnce({ latest, history: [latest], metadata: latest, marketContext: ranking('CN') });
    const wrapper = mount(TrendFollowingPage, { attachTo: document.body });
    await flushPromises();
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('V3');
    await wrapper.get('[data-testid="trend-row"]').get('[data-testid="row-research"]').trigger('click');
    await flushPromises();
    const detail = document.querySelector('[data-testid="trend-path-detail"]')!;
    expect(detail.textContent).toContain('Alpha V3');
    expect(detail.textContent).toContain('95.0');
    expect(detail.textContent).toContain('1.06');
    expect(document.querySelector('[data-testid="trend-alpha-contributions"]')!.textContent).toContain('32.0 分');
    unmountPage(wrapper);
  });

  it('virtualizes the full ranking without pagination and sorts the whole result', async () => {
    const items = Array.from({ length: 800 }, (_, index) => ({
      ...rankingSnapshot(), code: `STOCK${index}`, rank: index + 1, alphaScore: index / 8,
    }));
    apiMocks.ranking.mockResolvedValueOnce({ ...ranking('CN'), items });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(28);
    expect(wrapper.get('[data-testid="trend-ranking-count"]').text()).toContain('800');
    expect(wrapper.find('button[aria-label="下一页"]').exists()).toBe(false);
    const sort = wrapper.findAll('th button').find(button => button.text() === 'Alpha 得分')!;
    await sort.trigger('click');
    expect(wrapper.findAll('[data-testid="trend-row"]')[0]!.text()).toContain('STOCK799');
    await wrapper.get('[data-testid="trend-export-excel"]').trigger('click');
    await flushPromises();
    const allRows = vi.mocked(exportExcel).mock.calls.at(-1)![3];
    expect(allRows).toHaveLength(800);
    expect(allRows[0]).toContain('STOCK799');
    await wrapper.get('[data-testid="trend-ranking-search"]').setValue('stock700');
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(1);
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('STOCK700');
    await wrapper.get('[data-testid="trend-export-excel"]').trigger('click');
    await flushPromises();
    expect(vi.mocked(exportExcel).mock.calls.at(-1)![3]).toHaveLength(1);
    expect(vi.mocked(exportExcel).mock.calls.at(-1)![3][0]).toContain('STOCK700');
    await wrapper.get('[data-testid="trend-ranking-search"]').setValue('不存在');
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(0);
    expect(wrapper.text()).toContain('没有匹配的股票');
    await wrapper.get('[data-testid="trend-ranking-search"]').setValue('平安银行');
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(28);
    expect(wrapper.get('[data-testid="trend-ranking-count"]').text()).toContain('800 / 800');
    expect(apiMocks.ranking).toHaveBeenCalledTimes(1);
    unmountPage(wrapper);
  });

  it('filters by state on the full dataset before virtualization', async () => {
    const states = ['IDLE', 'WATCHING', 'CANDIDATE', 'TRENDING', 'WEAKENING', 'BROKEN'] as const;
    const items = Array.from({ length: 800 }, (_, index) => ({
      ...rankingSnapshot(),
      code: `STATE${index}`,
      name: `Stock ${index}`,
      rank: index + 1,
      alphaScore: index / 8,
      state: states[index % states.length],
    }));
    apiMocks.ranking.mockResolvedValueOnce({ ...ranking('CN'), items });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    const click = async (label: string) => {
      await wrapper.findAll('[data-testid="trend-state-filter"] button').find(button => button.text() === label)!.trigger('click');
    };
    await click('趋势健康');
    expect(wrapper.get('[data-testid="trend-ranking-count"]').text()).toContain('133 / 800');
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(133);
    expect(wrapper.findAll('[data-testid="trend-row"]').every(row => row.text().includes('趋势健康'))).toBe(true);
    await wrapper.get('[data-testid="trend-ranking-search"]').setValue('state795');
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(1);
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('STATE795');
    await wrapper.get('[data-testid="trend-ranking-search"]').setValue('');
    const sort = wrapper.findAll('th button').find(button => button.text() === 'Alpha 得分')!;
    await sort.trigger('click');
    expect(wrapper.findAll('[data-testid="trend-row"]')[0]!.text()).toContain('STATE795');
    await click('趋势破坏');
    expect(wrapper.get('[data-testid="trend-ranking-count"]').text()).toContain('133 / 800');
    expect(wrapper.findAll('[data-testid="trend-row"]')[0]!.text()).toContain('STATE797');
    unmountPage(wrapper);
  });

  it('requests only the selected historical date and preserves it for detail and refresh', async () => {
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    apiMocks.ranking.mockClear();
    apiMocks.previewRanking.mockClear();
    apiMocks.ranking.mockResolvedValueOnce({ ...ranking('CN'), tradeDate: '2026-08-27' });
    await wrapper.get('[data-testid="trend-date-input"]').setValue('2026-08-27');
    await flushPromises();
    expect(apiMocks.ranking.mock.calls).toEqual([['CN', '2026-08-27', 10]]);
    expect(apiMocks.breadthHistory.mock.calls).toEqual([
      ['CN', '2026-08-28', false, 10], ['CN', '2026-08-27', false, 10],
    ]);
    expect(apiMocks.previewRanking).not.toHaveBeenCalled();
    expect(apiMocks.candidates).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="trend-row"]').get('[data-testid="row-research"]').trigger('click');
    await flushPromises();
    await vi.waitFor(() => expect(apiMocks.detail).toHaveBeenLastCalledWith('000001.SZ', 'CN', 60, '2026-08-27', 10));
    await wrapper.get('[data-testid="trend-refresh"]').trigger('click');
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenLastCalledWith('CN', '2026-08-27', 10);
    unmountPage(wrapper);
  });

  it('requests rankings without waiting for the dates response', async () => {
    let resolveDates!: (value: { market: string; latest: string; items: string[] }) => void;
    apiMocks.dates.mockReturnValueOnce(new Promise(resolve => { resolveDates = resolve; }));
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenCalledWith('CN', undefined, 10);
    resolveDates({ market: 'CN', latest: '2026-08-28', items: ['2026-08-28'] });
    await flushPromises();
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(1);
    unmountPage(wrapper);
  });

  it('sorts ranking locally in both directions and displays rank trends with nulls last', async () => {
    const a = { ...rankingSnapshot(), code: 'A.US', name: 'Alpha', rank: 1, alphaScore: 90, rankChange5D: 2 };
    const b = { ...rankingSnapshot(), code: 'B.US', name: 'Beta', rank: 2, alphaScore: 80, rankChange5D: null, rankChange3D: 7,
      features: { ...snapshot().features, return10D: 0.5 } };
    const c = { ...rankingSnapshot(), code: 'C.US', name: 'Gamma', rank: 3, alphaScore: 70,
      rankChange1D: null, rankChange3D: null, rankChange5D: null };
    apiMocks.ranking.mockResolvedValueOnce({ ...ranking('CN'), items: [b, c, a] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    const order = () => wrapper.findAll('[data-testid="trend-row"]').map(row => row.findAll('td')[1]!.find('.font-mono').text());
    const click = async (label: string) => {
      const button = wrapper.findAll('th button').find(button => button.text() === label)!;
      await button.trigger('click');
    };
    expect(order()).toEqual(['A.US', 'B.US', 'C.US']);
    await click('Alpha 排名');
    expect(order()).toEqual(['C.US', 'B.US', 'A.US']);
    for (const label of ['Alpha 得分', '股票名称']) {
      await click(label);
      expect(order()).toEqual(['A.US', 'B.US', 'C.US']);
      await click(label);
      expect(order()).toEqual(['C.US', 'B.US', 'A.US']);
    }
    await setFieldSelect(wrapper, '[aria-label="趋势排名排序指标"]', 'return10D');
    expect(order()[0]).toBe('B.US');
    await click('排名趋势');
    expect(order()).toEqual(['B.US', 'A.US', 'C.US']);
    await click('排名趋势');
    expect(order()).toEqual(['A.US', 'B.US', 'C.US']);
    expect(wrapper.find('[aria-sort="ascending"]').text()).toContain('排名趋势');
    const trends = wrapper.findAll('[data-testid="trend-rank-changes"]');
    expect(trends[0]!.text()).toContain('1D');
    expect(trends[0]!.text()).toContain('+5');
    expect(trends[0]!.find('.text-market-up').text()).toBe('+5');
    expect(trends[0]!.find('.text-market-down').text()).toBe('-2');
    expect(trends[0]!.text()).not.toMatch(/[↑↓→]/);
    expect(trends[0]!.text()).toContain('3D');
    expect(trends[0]!.text()).toContain('-2');
    expect(trends[0]!.text()).toContain('5D');
    expect(trends[2]!.text()).toContain('—');
    expect(apiMocks.ranking).toHaveBeenCalledTimes(1);
    unmountPage(wrapper);
  });

  it('renders CN scope, regime, ranking, trend state in a compact desktop table', async () => {
    const wrapper = mount(TrendFollowingPage, { attachTo: document.body });
    await flushPromises();
    expect(wrapper.text()).toContain('A 股趋势池');
    expect(wrapper.text()).toContain('RISK_ON');
    expect(wrapper.get('[data-testid="trend-rank-changes"]').text()).toContain('0');
    expect(wrapper.text()).toContain('平安银行');
    expect(wrapper.text()).toContain('趋势健康');
    expect(wrapper.find('table').classes()).toContain('w-full');
    expect(wrapper.findAll('[data-testid="trend-row"]')[0]!.findAll('td')).toHaveLength(wrapper.get('[data-testid="trend-section"]').findAll('th[aria-sort]').length);
    expect(wrapper.text()).not.toContain('趋势观察');
    expect(wrapper.find('[data-testid="trend-candidate"]').exists()).toBe(false);
    expect(wrapper.find('[data-column="setupScore"]').exists()).toBe(true);
    expect(wrapper.find('[data-column="breakoutScore"]').exists()).toBe(false);
    expect(wrapper.text()).toContain('生命周期 / 天数');
    expect(wrapper.text()).toContain('12D');
    expect(wrapper.text()).toContain('脆弱性');
    expect(wrapper.find('[aria-label="查看 市场得分 说明"]').exists()).toBe(true);
    expect(wrapper.find('[aria-label="查看 Alpha 得分 说明"]').exists()).toBe(true);
    unmountPage(wrapper);
  });

  it('renders market, lifecycle, transition and significant mover changes', async () => {
    const current = snapshot('CN');
    apiMocks.ranking.mockResolvedValueOnce({
      ...ranking('CN'),
      changes: {
        previousTradeDate: '2026-08-27',
        marketScoreChange: 2.5,
        breadthScoreChange: -1.5,
        newCandidates: [{ code: current.code, name: current.name, currentState: current.state, previousState: 'WATCHING', previousRank: 4,
          rankChange: 3, trendScoreChange: 4, rsScoreChange: 2, alphaScoreChange: 3 }],
        newWeakening: [], newBroken: [],
        transitions: [{ code: current.code, name: current.name, currentState: current.state, previousState: 'CANDIDATE', previousRank: 2,
          rankChange: 1, trendScoreChange: 2, rsScoreChange: 1, alphaScoreChange: 2 }],
        movers: [{ code: current.code, name: current.name, currentState: current.state, previousState: 'CANDIDATE', previousRank: 6,
          rankChange: 5, trendScoreChange: 7, rsScoreChange: 6, alphaScoreChange: 8 }],
      },
    });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();

    expect(wrapper.get('[data-testid="trend-market-score-change"]').text()).toContain('+2.5');
    expect(wrapper.get('[data-testid="trend-breadth-score-change"]').text()).toContain('-1.5');
    expect(wrapper.get('[data-testid="trend-mover"]').text()).toContain('Trend +7.0');
    expect(wrapper.get('[data-testid="trend-mover"]').text()).toContain('RS +6.0');
    expect(wrapper.get('[data-testid="trend-changes-scroll"]').classes()).toEqual(
      expect.arrayContaining(['max-h-[32rem]', 'overflow-y-auto']),
    );
    unmountPage(wrapper);
  });





  it('documents explanations and formulas for trend-following key indicators', () => {
    expect(trendIndicatorDescriptions.alpha).toContain('Alpha V3');
    expect(trendIndicatorDescriptions.alpha).toContain('0.40×Trend');
    expect(trendIndicatorDescriptions.trend).toContain('Momentum');
    expect(trendIndicatorDescriptions.trend).toContain('0.30×SlopePercentile');
    expect(trendIndicatorDescriptions.relativeStrength).toContain('RS =');
    expect(trendIndicatorDescriptions.weightedSlope).toContain('20 个交易日');
    expect(trendIndicatorDescriptions.slopePercentile).toContain('横截面百分位');
    expect(trendIndicatorDescriptions.slopePercentile).toContain('不是 raw slope');
    expect(trendIndicatorDescriptions.atr).toContain('ATR20 = Mean(TR, 20)');
  });

  it('keeps target-date data coverage separate from history coverage', () => {
    expect(trendIndicatorDescriptions.dataCoverage).toContain('只检查成分股在该日是否存在日线记录');
    expect(trendIndicatorDescriptions.dataCoverage).toContain('Data Coverage = DataReadyCount / UniverseSize');
    expect(trendIndicatorDescriptions.dataCoverage).toContain('不包含历史长度检查');
    expect(trendIndicatorDescriptions.dataCoverage).toContain('feature/history coverage 阶段单独检查');
    expect(trendIndicatorDescriptions.dataCoverage).not.toContain('当日收盘数据且历史长度足够');
  });

  it('documents candidate state conditions exactly', () => {
    expect(trendIndicatorDescriptions.candidate).toContain('CANDIDATE 状态数');
    expect(trendIndicatorDescriptions.candidate).toContain('不包含其他趋势状态');
  });

  it('documents continuous setup without boolean rewards', () => {
    expect(trendIndicatorDescriptions.breakout).toContain('max(0.85×B(z10),B(z20))');
    expect(trendIndicatorDescriptions.breakout).toContain('sigmoid(z/0.15)');
    expect(trendIndicatorDescriptions.path).toContain('Signed Efficiency 仅解释');
  });



  it('switches to US S&P 500 snapshots', async () => {
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    useMarketStore().market = 'US';
    await flushPromises();
    expect(apiMocks.dates).toHaveBeenLastCalledWith('US', 10);
    expect(apiMocks.ranking).toHaveBeenLastCalledWith('US', undefined, 10);
    expect(apiMocks.breadthHistory.mock.calls).toEqual([
      ['CN', '2026-08-28', false, 10], ['US', '2026-08-28', false, 10],
    ]);
    expect(wrapper.text()).toContain('美股趋势池');
    expect(wrapper.text()).toContain('Apple');
    unmountPage(wrapper);
  });

  it('opens a centered dialog with ranking chart, risk metrics and history', async () => {
    const wrapper = mount(TrendFollowingPage, { attachTo: document.body });
    await flushPromises();
    (document.body.querySelector('[data-testid="trend-row"] [data-testid="row-research"]') as HTMLElement).click();
    await flushPromises();
    expect(apiMocks.detail).toHaveBeenCalledWith('000001.SZ', 'CN', 60, '2026-08-28', 10);
    expect(marketDataApi.dailyBars).not.toHaveBeenCalled();
    const dialog = document.body.querySelector('[data-testid="trend-detail"]')!;
    const shell = dialog.closest('[role="dialog"]')!;
    expect(shell.classList.contains('top-1/2')).toBe(true);
    expect(shell.querySelector('[role="tablist"]')?.textContent).toContain('持仓');
    expect(dialog.querySelector('[data-testid="trend-rank-history"]')).not.toBeNull();
    expect(dialog.querySelector('[data-testid="rank-chart"]')).not.toBeNull();
    expect(dialog.querySelector('[data-testid="trend-rank-history"]')).not.toBeNull();
    expect(document.body.textContent).toContain('Alpha Score Breakdown');
    expect(document.body.textContent).toContain('Weighted slope 10D');
    expect(document.body.textContent).toContain('Return 2D / 5D / 10D');
    expect(document.body.textContent).toContain('5D / 10D Breakout');
    expect(dialog.textContent).toContain('92.0 / 90.0');
    expect(document.body.textContent).not.toContain('55D');
    expect(dialog.textContent).not.toContain('60D');
    expect(document.body.querySelector('[data-testid="trend-history"]')).not.toBeNull();
    unmountPage(wrapper);
  });

  it('runs latest data without sending the selected snapshot date', async () => {
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    await wrapper.get('[data-testid="trend-run-latest"]').trigger('click');
    await flushPromises();
    expect(apiMocks.run).toHaveBeenCalledWith('CN', undefined, 10);
    unmountPage(wrapper);
  });

  it('keeps every control in the snapshot action bar the same height', async () => {
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();

    const controls = [
      wrapper.get('[data-testid="trend-refresh"]'),
      wrapper.get('[data-testid="trend-run-latest"]'),
    ];
    controls.forEach(control => expect(control.classes()).toContain('h-10'));
    unmountPage(wrapper);
  });

  it('renders empty and error states', async () => {
    apiMocks.ranking.mockRejectedValueOnce(new Error('snapshot missing'));
    const errored = mount(TrendFollowingPage);
    await flushPromises();
    expect(errored.text()).toContain('snapshot missing');
    unmountPage(errored);
    apiMocks.ranking.mockResolvedValueOnce({ ...ranking('CN'), items: [], candidates: [] });
    apiMocks.candidates.mockResolvedValueOnce({ market: 'CN', tradeDate: '2026-08-28', summary: ranking('CN'), items: [] });
    const empty = mount(TrendFollowingPage);
    await flushPromises();
    expect(empty.text()).toContain('暂无趋势快照');
    expect(empty.text()).not.toContain('暂无策略候选');
    expect(empty.text()).not.toContain('趋势观察');
    unmountPage(empty);
  });

  it('uses preview snapshots for ranking without a separate observation table', async () => {
    const previewSnap = {
      ...snapshot('CN'),
      tradeDate: '2026-09-10',
      name: '贵州茅台',
      code: '600519.SH',
      state: 'CANDIDATE' as const,

    };
    mockPreview({
      ...ranking('CN'),
      status: 'completed',
      tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:00:00Z',
      dataAsOf: '2026-09-10T05:59:00Z',
      provider: 'easyquotation_tencent',
      snapshots: [previewSnap],
    });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();

    expect(apiMocks.previewRanking).toHaveBeenCalledWith('CN', 10);
    expect(apiMocks.breadthHistory.mock.calls).toEqual([['CN', undefined, true, 10]]);
    expect(apiMocks.candidates).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('贵州茅台');
    expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('趋势候选');
    expect(wrapper.find('[data-testid="trend-candidate"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="research-provider"]').text()).toBe('Tencent');
    expect(wrapper.find('[data-testid="trend-run-latest"]').exists()).toBe(false);
    await wrapper.get('[data-testid="research-mode-official"]').trigger('click');
    await flushPromises();
    expect(apiMocks.candidates).not.toHaveBeenCalled();
    expect(wrapper.find('[data-testid="trend-run-latest"]').exists()).toBe(true);
    unmountPage(wrapper);
  });

  it('keeps preview latest while loading official history for charts', async () => {
    const previewSnap = {
      ...snapshot('CN'),
      tradeDate: '2026-09-10',
      name: '贵州茅台',
      code: '600519.SH',
      alphaScore: 91,
      state: 'CANDIDATE' as const,

    };
    apiMocks.detailHistory.mockResolvedValue({ history: [snapshot('CN'), previewSnap] });
    mockPreview({
      ...ranking('CN'),
      status: 'completed',
      tradeDate: '2026-09-10',
      previewTime: '2026-09-10T06:00:00Z',
      dataAsOf: '2026-09-10T05:59:00Z',
      provider: 'easyquotation_tencent',
      snapshots: [previewSnap],
    });
    apiMocks.detail.mockResolvedValue({
      market: 'CN',
      metadata: { market: 'CN', code: '600519.SH', name: '贵州茅台' },
      latest: {
        ...snapshot('CN'), code: '600519.SH', name: '贵州茅台',
        alphaScore: 60, state: 'WATCHING',
      },
      history: [snapshot('CN')],
      marketContext: ranking('CN'),
    });
    const wrapper = mount(TrendFollowingPage, { attachTo: document.body });
    await flushPromises();
    (document.body.querySelector('[data-testid="trend-row"] [data-testid="row-research"]') as HTMLElement).click();
    await flushPromises();

    expect(apiMocks.detail).not.toHaveBeenCalled();
    expect(apiMocks.detailHistory).toHaveBeenCalledWith('600519.SH', 'CN', '2026-09-10', 60, 10);
    const dialog = document.body.querySelector('[data-testid="trend-detail"]')!;
    expect(dialog.querySelector('[data-testid="trend-path-detail"]')!.textContent).toContain('Alpha V391.0');
    expect(dialog.textContent).toContain('"version": 3');
    expect(dialog.textContent).toContain('候选');
    expect(dialog.textContent).toContain('趋势健康');
    expect(dialog.textContent).not.toContain('"alpha": 60');
    expect(dialog.querySelector('[data-testid="trend-rank-history"]')).not.toBeNull();
    expect(dialog.querySelector('[data-testid="trend-history"]')).not.toBeNull();
    const chartHistory = wrapper.getComponent(TrendRankHistoryChart).props('history');
    expect(chartHistory.map(row => row.tradeDate)).toEqual(['2026-08-28', '2026-09-10']);
    expect(chartHistory.map(row => row.isPreview)).toEqual([false, true]);
    expect(wrapper.getComponent(TrendFragilityHistoryChart).props('history')).toEqual(chartHistory);
    expect(dialog.querySelector('[data-testid="trend-history"]')?.textContent).not.toContain('2026-09-10');
    unmountPage(wrapper);
  });

  it('shows lifecycle with age and keeps age sorting in the ranking table', async () => {
    apiMocks.ranking.mockResolvedValueOnce({
      ...ranking('CN'),
      items: [
        { ...rankingSnapshot(), code: 'A.US', name: 'Alpha', rank: 1, trendDurationDays: 2 },
        { ...rankingSnapshot(), code: 'B.US', name: 'Beta', rank: 2, trendDurationDays: 12 },
        { ...rankingSnapshot(), code: 'C.US', name: 'Gamma', rank: 3, trendDurationDays: 0 },
        { ...rankingSnapshot(), code: 'D.US', name: 'Delta', rank: 4, trendDurationDays: null },
      ],
    });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    const order = () => wrapper.findAll('[data-testid="trend-row"]').map(row => row.findAll('td')[1]!.find('.font-mono').text());
    const header = wrapper.findAll('th button').find(button => button.text().includes('生命周期 / 天数'));
    expect(header).toBeTruthy();
    expect(wrapper.text()).toContain('生命周期 / 天数');
    expect(wrapper.text()).toContain('12D');
    expect(wrapper.text()).toContain('脆弱性');
    expect(order()).toEqual(['A.US', 'B.US', 'C.US', 'D.US']);
    await header!.trigger('click');
    expect(order()).toEqual(['B.US', 'A.US', 'C.US', 'D.US']);
    await header!.trigger('click');
    expect(order()).toEqual(['C.US', 'A.US', 'B.US', 'D.US']);
    unmountPage(wrapper);
  });


  it('loads only status for official, lazily downloads Preview once, and refreshes the visible mode', async () => {
    mockPreview({ ...ranking('CN'), status: 'completed', previewTime: '2026-08-28T10:00:00Z', dataAsOf: null, provider: 'yfinance', snapshots: [snapshot()] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenCalledWith('CN', undefined, 10);
    expect(apiMocks.previewStatus).toHaveBeenCalledTimes(1);
    expect(apiMocks.previewRanking).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="research-data-mode-badge"]').text()).toContain('正式收盘');
    await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
    await flushPromises();
    expect(apiMocks.previewRanking).toHaveBeenCalledTimes(1);
    expect(wrapper.get('[data-testid="research-provider"]').text()).toBe('Yahoo Finance');
    await wrapper.get('[data-testid="research-mode-official"]').trigger('click');
    await wrapper.get('[data-testid="trend-refresh"]').trigger('click');
    await flushPromises();
    expect(apiMocks.previewStatus).toHaveBeenCalledTimes(2);
    expect(apiMocks.previewRanking).toHaveBeenCalledTimes(1);
    await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
    await flushPromises();
    expect(apiMocks.previewRanking).toHaveBeenCalledTimes(1);
    await wrapper.get('[data-testid="trend-refresh"]').trigger('click');
    await flushPromises();
    expect(apiMocks.previewStatus).toHaveBeenCalledTimes(3);
    expect(apiMocks.previewRanking).toHaveBeenCalledTimes(2);
    expect(apiMocks.breadthHistory).toHaveBeenCalledTimes(6);
    unmountPage(wrapper);
  });

  it.each(['failed', 'incomplete'])('shows %s Preview metadata without downloading rows', async (status) => {
    mockPreview({ ...{ ...ranking('CN'), status: 'completed', previewTime: '2026-08-28T10:00:00Z', dataAsOf: null, provider: 'yfinance', snapshots: [snapshot()] }, status, warnings: ['预演数据不完整'] });
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(apiMocks.previewRanking).not.toHaveBeenCalled();
    await wrapper.get('[data-testid="research-mode-preview"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="research-preview-reason"]').text()).toContain('预演数据不完整');
    expect(apiMocks.previewRanking).not.toHaveBeenCalled();
    unmountPage(wrapper);
  });

  it('keeps the ranking and candidates when the breadth request fails', async () => {
    apiMocks.ranking.mockResolvedValue(ranking('CN'));
    apiMocks.dates.mockResolvedValue({ items: ['2026-08-28'] });
    apiMocks.previewStatus.mockResolvedValue(null);
    apiMocks.breadthHistory.mockRejectedValue(new Error('history failed'));
    const wrapper = mount(TrendFollowingPage);
    await flushPromises();
    expect(wrapper.get('[data-testid="trend-breadth"]').text()).toContain('重试趋势广度');
    expect(wrapper.findAll('[data-testid="trend-row"]')).toHaveLength(1);
    expect(wrapper.text()).toContain('平安银行');
    unmountPage(wrapper);
  });

  it('does not open the initial deep link after a preview and official round trip', async () => {
    const { createMemoryHistory, createRouter } = await import('vue-router');
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/source', component: TrendFollowingPage }] });
    await router.push('/source?market=CN&symbol=000001.SZ&tradeDate=2026-08-28');
    await router.isReady();
    mockPreview({ ...ranking('CN'), status: 'completed', previewTime: '2026-08-28T06:00:00Z', snapshots: [snapshot()] });
    let finish!: () => void;
    apiMocks.ranking.mockReturnValueOnce(new Promise(resolve => { finish = () => resolve(ranking('CN')); }));
    const wrapper = mount(TrendFollowingPage, { global: { plugins: [router, createPinia()], stubs: { StockDetailDialog: true } } });
    try {
      await flushPromises();
      for (const mode of ['preview', 'official']) {
        await wrapper.get(`[data-testid="research-mode-${mode}"]`).trigger('click');
        await flushPromises();
      }
      expect(apiMocks.ranking).toHaveBeenCalledTimes(2);
      finish();
      await flushPromises();
      expect(wrapper.getComponent(StockDetailDialog).props('stock')).toBeNull();
      expect(wrapper.get('[data-testid="trend-row"]').text()).toContain('平安银行');
    } finally {
      unmountPage(wrapper);
    }
  });

  it('opens a dated official source link without switching to Preview', async () => {
    const { createMemoryHistory, createRouter } = await import('vue-router');
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/source', component: TrendFollowingPage }] });
    await router.push('/source?market=CN&symbol=000001.SZ&tradeDate=2026-08-28');
    await router.isReady();
    const wrapper = mount(TrendFollowingPage, { global: { plugins: [router] } });
    await flushPromises();
    expect(apiMocks.ranking).toHaveBeenCalledWith('CN', '2026-08-28', 10);
    expect(apiMocks.detail).toHaveBeenCalledWith('000001.SZ', 'CN', 60, '2026-08-28', 10);
    expect(apiMocks.previewRanking).not.toHaveBeenCalled();
    unmountPage(wrapper);
  });

  it.each(['strong', '.font-mono'])('opens market data from ranking identity %s and trend research from its shortcut', async target => {
    const wrapper = mount(TrendFollowingPage, { attachTo: document.body });
    await flushPromises();
    await wrapper.get('[data-testid="trend-row"]').get(target).trigger('click');
    await flushPromises();
    await vi.dynamicImportSettled();
    expect(document.body.querySelector('[role="tab"][data-state="active"]')?.textContent).toBe('行情');
    expect(apiMocks.detail).not.toHaveBeenCalled();
    expect(marketDataApi.dailyBars).toHaveBeenCalled();
    const dialog = document.body.querySelector('[role="dialog"]')!;
    (dialog.querySelector('[data-slot="dialog-close"]') as HTMLElement).click();
    await flushPromises();
    await wrapper.get('[data-testid="trend-row"]').get('[data-testid="row-research"]').trigger('click');
    await flushPromises();
    expect(document.body.querySelector('[role="tab"][data-state="active"]')?.textContent).toBe('趋势');
    unmountPage(wrapper);
  });

  it('keeps all Entry routes visible, sorts them independently and exports their status and reasons', async () => {
    apiMocks.ranking.mockResolvedValueOnce({ ...ranking('CN'), items: [
      { ...rankingSnapshot(), code: 'BOTH.US', name: '双重确认', rank: 1, entryType: 'BREAKOUT_AND_PULLBACK', entryScore: 88,
        features: { entryVersion: 2, entryBreakoutScore: 88, entryBreakoutStatus: 'CONFIRMED', entryBreakoutReason: '突破确认',
          entryMa5Score: 85, entryMa5Status: 'CONFIRMED', entryMa5Reason: '回踩收回' } },
      { ...rankingSnapshot(), code: 'WAIT.US', name: '等待样本', rank: 2, entryType: 'NONE', entryScore: 92,
        features: { entryVersion: 2, entryMa5Score: 92, entryMa5Status: 'PULLING_BACK', entryMa5Reason: '尚未收回支撑' } },
    ] });
    const wrapper = mount(TrendFollowingPage); await flushPromises();
    expect(wrapper.get('[data-code="BOTH.US"] [data-column="entryType"]').text()).toContain('突破 + 回踩');
    expect(wrapper.get('[data-code="BOTH.US"] [data-column="entryMa5Status"]').text()).toContain('回踩收回');
    expect(wrapper.get('[data-code="WAIT.US"] [data-column="entryMa5Score"]').text()).toBe('92.0');
    expect(wrapper.get('[data-code="WAIT.US"] [data-column="entryMa5Status"]').text()).toContain('回踩中');
    const header = (text: string) => wrapper.findAll('th').find(th => th.text().includes(text))!.get('button');
    await header('MA5 回踩质量').trigger('click');
    expect(wrapper.findAll('[data-testid="trend-row"]')[0]!.attributes('data-code')).toBe('WAIT.US');
    await header('MA5 回踩状态').trigger('click');
    expect(wrapper.findAll('[data-testid="trend-row"]')[0]!.attributes('data-code')).toBe('BOTH.US');
    await wrapper.get('[data-testid="trend-export-excel"]').trigger('click'); await flushPromises();
    const [, , columns, rows] = vi.mocked(exportExcel).mock.calls.at(-1)!;
    const scoreIndex = columns.findIndex(c => c.label === 'MA5 回踩质量');
    const stateIndex = columns.findIndex(c => c.label === 'MA5 回踩状态');
    const reasonIndex = columns.findIndex(c => c.label === 'MA5 回踩状态原因');
    expect(rows[0]![scoreIndex]).toBe(85);
    expect(rows[0]![stateIndex]).toBe('已确认');
    expect(rows[0]![reasonIndex]).toBe('回踩收回');
    expect(rows[1]![scoreIndex]).toBe(92);
    expect(rows[1]![stateIndex]).toBe('回踩中');
    expect(rows.every(row => row.length === columns.length)).toBe(true);
    unmountPage(wrapper);
  });
});
