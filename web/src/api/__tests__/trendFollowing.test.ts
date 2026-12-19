import { beforeEach, describe, expect, it, vi } from 'vitest';
import apiClient from '../index';
import { trendFollowingApi } from '../trendFollowing';

vi.mock('../index', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

function tableDto(data: Record<string, unknown>) {
  const items = data.items as Record<string, unknown>[];
  const columns = [...new Set(items.flatMap(row => Object.keys(row).filter(key => key !== 'features' && key !== 'score_breakdown')))];
  const features = [...new Set(items.flatMap(row => Object.keys((row.features ?? {}) as object)))];
  return { ...data, items: undefined, table: { columns, feature_columns: features,
    rows: items.map(row => [...columns.map(key => row[key] ?? null),
      ...features.map(key => (row.features as Record<string, unknown> | undefined)?.[key] ?? null)]),
  } };
}

describe('trendFollowingApi', () => {
  beforeEach(() => vi.clearAllMocks());

  it('maps event-study metrics and forwards the official research filters', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ data: { market: 'US', box_feature_coverage: { feature_coverage: .5, continuous_complete_since: '2026-09-01' },
      events: [{ strategy: 'MEAN_REVERSION', trade_date: '2026-09-01', context: { rsi14: 25, distance_from_ma20_atr: -2 },
        horizons: [{ days: 20, excess_status: 'pending' }] }] } });
    const result = await trendFollowingApi.eventStudy('US', '2026-01-01', '2026-09-01', 'RISK_OFF', 'MEAN_REVERSION');
    expect(apiClient.get).toHaveBeenCalledWith('/api/v1/trend-following/event-study', {
      params: { trend_period: 10, market: 'US', start_date: '2026-01-01', end_date: '2026-09-01', regime: 'RISK_OFF', strategy: 'MEAN_REVERSION', offset: 0, limit: 100 }, signal: undefined,
    });
    expect(result.boxFeatureCoverage.continuousCompleteSince).toBe('2026-09-01');
    expect(result.events[0]?.context.distanceFromMa20Atr).toBe(-2);
    expect(result.events[0]?.horizons[0]?.excessStatus).toBe('pending');
  });

  it('uses separate summary and events contracts', async () => {
    vi.mocked(apiClient.get).mockResolvedValueOnce({ data: { groups: [], event_count: 200 } });
    expect(await trendFollowingApi.eventStudySummary('CN', '2026-08-01', '2026-09-30', 'ALL')).toEqual({ groups: [], eventCount: 200 });
    expect(apiClient.get).toHaveBeenLastCalledWith('/api/v1/trend-following/event-study/summary', {
      params: { trend_period: 10, market: 'CN', start_date: '2026-08-01', end_date: '2026-09-30', regime: 'ALL' }, signal: undefined,
    });
    vi.mocked(apiClient.get).mockResolvedValueOnce({ data: { events: [], event_count: 200, offset: 100, limit: 100 } });
    expect(await trendFollowingApi.eventStudyEvents('CN', '2026-08-01', '2026-09-30', 'ALL', 'BOX_BREAKOUT', 100)).toEqual({ events: [], eventCount: 200, offset: 100, limit: 100 });
    expect(apiClient.get).toHaveBeenLastCalledWith('/api/v1/trend-following/event-study/events', {
      params: { trend_period: 10, market: 'CN', start_date: '2026-08-01', end_date: '2026-09-30', regime: 'ALL', strategy: 'BOX_BREAKOUT', offset: 100, limit: 100 }, signal: undefined,
    });
  });

  it('converts nested snapshot fields and scopes ranking to market/date', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ data: tableDto({
      trade_date: '2026-08-28', market: 'US', items: [{ code: 'AAPL.US', alpha_score: 82,
        score_breakdown: { trend: { weighted_r2: 90 }, rs: { score: 57 }, setup: { volume_quality: 80 },
          path: { concentration_quality: 88 }, alpha: { version: 3, components: { trend: 80, rs: 70, setup: 60, path: 90 } } },
        features: { alpha_version: 3, path_score: 95, setup_score: 80,
          positive_return_concentration: .3, atr_expansion_ratio: 1.1, downside_control_quality: 90, return_5d: 0.03, return_10d: 0.06, return_20d: 0.1, weighted_r2: 0.9,
          rs_5d: 0.01, rs_10d: 0.02, trend_candidate: true, trend_resume: false, r2_quality: 90, volume_quality: 80, concentration_quality: 88 } }],
      changes: {
        previous_trade_date: '2026-08-27',
        market_score_change: 2.5,
        breadth_score_change: 4,
        new_candidates: [],
        new_weakening: [],
        new_broken: [],
        transitions: [],
        movers: [{ current: { code: 'AAPL.US' }, previous_rank: 5, rank_change: 4,
          trend_score_change: 3, rs_score_change: 2, alpha_score_change: 2.5 }],
      },
    }) });
    const result = await trendFollowingApi.ranking('US', '2026-08-28');
    expect(apiClient.get).toHaveBeenCalledWith('/api/v1/trend-following/ranking/table', {
      params: { trend_period: 10, market: 'US', trade_date: '2026-08-28' },
    });
    expect(result.items[0]).toMatchObject({ alphaScore: 82,
      features: {
      alphaVersion: 3, pathScore: 95, setupScore: 80, positiveReturnConcentration: .3,
      atrExpansionRatio: 1.1, downsideControlQuality: 90, return5D: 0.03, return10D: 0.06, return20D: 0.1, weightedR2: 0.9,
      rs5D: 0.01, rs10D: 0.02, trendCandidate: true, trendResume: false,
      r2Quality: 90, volumeQuality: 80, concentrationQuality: 88,
    } });
    expect(result.items[0]).not.toHaveProperty('scoreBreakdown');
    expect(result.changes).toMatchObject({
      previousTradeDate: '2026-08-27',
      marketScoreChange: 2.5,
      breadthScoreChange: 4,
      movers: [{ previousRank: 5, rankChange: 4, trendScoreChange: 3, rsScoreChange: 2 }],
    });
  });

  it('preserves day quality scores in official and preview compact tables', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ data: { table: {
      columns: ['code', 'rank', 'alpha_score'],
      feature_columns: ['return_10d_quality', 'return_20d_quality', 'rs_5d_quality', 'rs_10d_quality', 'rs_20d_quality'],
      rows: [['AAPL.US', 1, 82, 42, 50, 0, 35, 13], ['MSFT.US', 2, 72, null, 10, 20, 30, null]],
    } } });
    const official = await trendFollowingApi.ranking('US');
    const preview = await trendFollowingApi.previewRanking('US');
    for (const items of [official.items, preview?.snapshots]) {
      expect(items?.map(row => row.features)).toEqual([
        { return10DQuality: 42, return20DQuality: 50, rs5DQuality: 0, rs10DQuality: 35, rs20DQuality: 13 },
        { return10DQuality: null, return20DQuality: 10, rs5DQuality: 20, rs10DQuality: 30, rs20DQuality: null },
      ]);
    }
  });

  it('uses snapshot endpoints and submits asynchronous historical runs', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ data: { items: [] } });
    vi.mocked(apiClient.post).mockResolvedValue({ data: { task_id: 'task-1', status: 'pending', market: 'CN' } });
    await trendFollowingApi.dates('CN');
    await trendFollowingApi.candidates('CN', '2026-08-28');
    await trendFollowingApi.detail('000001.SZ', 'CN', 60, '2026-06-01');
    const result = await trendFollowingApi.run('CN', '2026-08-28');
    await trendFollowingApi.run('CN');
    expect(apiClient.get).toHaveBeenCalledWith('/api/v1/trend-following/dates', { params: { trend_period: 10, market: 'CN' } });
    expect(apiClient.get).toHaveBeenCalledWith('/api/v1/trend-following/candidates', {
      params: { trend_period: 10, market: 'CN', trade_date: '2026-08-28' },
    });

    expect(apiClient.get).toHaveBeenCalledWith('/api/v1/trend-following/000001.SZ', {
      params: { trend_period: 10, market: 'CN', limit: 60, trade_date: '2026-06-01' },
    });
    expect(apiClient.post).toHaveBeenCalledWith('/api/v1/trend-following/run', {
      trend_period: 10, market: 'CN', trade_date: '2026-08-28',
    });
    expect(apiClient.post).toHaveBeenCalledWith('/api/v1/trend-following/run', {
      trend_period: 10, market: 'CN', trade_date: null,
    });
    expect(result.taskId).toBe('task-1');
  });


});

it('maps ranking snapshot rank changes including null and zero with the bounded DTO mapper', async () => {
  vi.mocked(apiClient.get).mockResolvedValue({ data: tableDto({ items: [
    { rank_change_1d: 5, rank_change_3d: -17, rank_change_5d: 32 },
    { rank_change_1d: 0, rank_change_3d: null, rank_change_5d: null },
  ] }) });
  const items = (await trendFollowingApi.ranking('CN')).items;
  expect(items).toMatchObject([
    { rankChange1D: 5, rankChange3D: -17, rankChange5D: 32, features: {} },
    { rankChange1D: 0, rankChange3D: null, rankChange5D: null, features: {} },
  ]);
  expect(items[0]).not.toHaveProperty('scoreBreakdown');
  expect(items[1]).not.toHaveProperty('scoreBreakdown');
});

it('keeps null ranking scalars from the DTO instead of coercing them to zero or IDLE', async () => {
  vi.mocked(apiClient.get).mockResolvedValue({ data: tableDto({ items: [{
    code: 'NULL.US', rank: 4, alpha_score: 55,
    state: null, trend_score: null, rs_score: null, breakout_score: null,
    atr: null, reference_price: null,
  }] }) });
  const item = (await trendFollowingApi.ranking('CN')).items[0]!;
  expect(item.state).toBeNull();
  expect(item.trendScore).toBeNull();
  expect(item.rsScore).toBeNull();
  expect(item.breakoutScore).toBeNull();
  expect(item.atr).toBeNull();
  expect(item.referencePrice).toBeNull();
  expect(item.alphaScore).toBe(55);
});

it('loads preview snapshots through toCamelCase and treats 404 as null', async () => {
  vi.mocked(apiClient.get).mockResolvedValue({ data: {
    status: 'completed',
    trade_date: '2026-09-10',
    preview_time: '2026-09-10T03:00:00Z',
    data_as_of: '2026-09-10T14:34:59-04:00',
    provider: 'yfinance',
    snapshots: [{ code: 'AAPL.US', alpha_score: 82, market_regime: 'RISK_ON' }],
  } });
  const preview = await trendFollowingApi.preview('US');
  expect(apiClient.get).toHaveBeenCalledWith('/api/v1/trend-following/preview', { params: { trend_period: 10, market: 'US' } });
  expect(preview).toMatchObject({
    tradeDate: '2026-09-10',
    previewTime: '2026-09-10T03:00:00Z',
    dataAsOf: '2026-09-10T14:34:59-04:00',
    provider: 'yfinance',
    snapshots: [{ alphaScore: 82, marketRegime: 'RISK_ON' }],
  });
  vi.mocked(apiClient.get).mockRejectedValue({ parsedError: { status: 404, title: 'x', message: 'missing', rawMessage: 'missing', category: 'http_error' } });
  await expect(trendFollowingApi.preview('CN')).resolves.toBeNull();
});

it('loads lightweight preview status and preserves missing-cache null semantics', async () => {
  vi.mocked(apiClient.get).mockResolvedValueOnce({ data: {
    status: 'completed', market: 'CN', trade_date: '2026-09-11', preview_time: '2026-09-11T06:00:00Z',
    data_as_of: null, provider: 'yfinance', snapshot_count: 3794, warnings: [],
  } });
  const status = await trendFollowingApi.previewStatus('CN');
  expect(apiClient.get).toHaveBeenLastCalledWith('/api/v1/trend-following/preview/status', { params: { trend_period: 10, market: 'CN' } });
  expect(status).toMatchObject({ tradeDate: '2026-09-11', snapshotCount: 3794 });
  expect(status).not.toHaveProperty('snapshots');
  vi.mocked(apiClient.get).mockRejectedValueOnce({ response: { status: 404 } });
  await expect(trendFollowingApi.previewStatus('US')).resolves.toBeNull();
});

it('loads aggregated breadth with market, cutoff and preview mode', async () => {
  const counts = { IDLE: 10, WATCHING: 20, CANDIDATE: 10, TRENDING: 50, WEAKENING: 5, BROKEN: 5 };
  vi.mocked(apiClient.get).mockResolvedValue({ data: {
    market: 'US', dates: ['2026-09-11', '2026-09-14'], official_count: 1,
    preview_date: '2026-09-14', preview_time: null, generated_at: null, warnings: [],
    points: [{ trade_date: '2026-09-14', trend_breadth: 0.5, is_preview: true, state_counts: counts }],
  } });
  const result = await trendFollowingApi.breadthHistory('US', '2026-09-14', true);
  expect(apiClient.get).toHaveBeenLastCalledWith('/api/v1/trend-following/breadth-history', {
    params: { trend_period: 10, market: 'US', days: 30, as_of: '2026-09-14', include_preview: true },
  });
  expect(result).toMatchObject({ officialCount: 1, previewDate: '2026-09-14',
    points: [{ tradeDate: '2026-09-14', trendBreadth: 0.5, isPreview: true, stateCounts: counts }] });
  expect(result.points[0]!.stateCounts.TRENDING).toBe(50);
  expect(result.points[0]!.stateCounts).not.toHaveProperty('trending');
});
it('sends bounded transition filters and maps rank delta', async () => {
  vi.mocked(apiClient.get).mockResolvedValue({ data: { items: [{ rank_delta: 9, is_preview: false }] } });
  const result = await trendFollowingApi.transitions('CN', 5, 'deteriorating', '2026-09-14', true);
  expect(apiClient.get).toHaveBeenLastCalledWith('/api/v1/trend-following/transitions', {
    params: { trend_period: 10, market: 'CN', days: 5, direction: 'deteriorating', limit: 20, as_of: '2026-09-14', include_preview: true },
  });
  expect(result.items[0]).toMatchObject({ rankDelta: 9, isPreview: false });
});


it('preserves decimal risk sizing through official detail and preview camelCase conversion', async () => {
  const snapshot = { features: { return_10d_percentile: 0, return_20d_percentile: 87, atr_percent: .02, previous_low_10: 24, risk_sizing: {
    risk_budget_pct: .01, max_position_pct: .25, atr_multiple: 2.5,
    atr_stop_pct: .05, structure_stop_pct: .04, stop_loss_pct: .05,
    stop_price: 23.75, suggested_position_pct: .2, stop_basis: 'ATR',
  } } };
  vi.mocked(apiClient.get).mockResolvedValue({ data: { latest: snapshot, snapshots: [snapshot] } });
  const official = (await trendFollowingApi.detail('000001.SZ', 'CN')).latest;
  const preview = (await trendFollowingApi.preview('CN'))!.snapshots[0]!;
  const previewDetail = (await trendFollowingApi.previewDetail('000001.SZ', 'CN')).latest;
  for (const row of [official, preview, previewDetail]) {
    expect(row.features).toMatchObject({ return10dPercentile: 0, return20dPercentile: 87 });
    expect(row.features).toMatchObject({ atrPercent: .02, previousLow10: 24, riskSizing: {
      riskBudgetPct: .01, maxPositionPct: .25, atrMultiple: 2.5,
      atrStopPct: .05, structureStopPct: .04, stopLossPct: .05,
      stopPrice: 23.75, suggestedPositionPct: .2, stopBasis: 'ATR',
    } });
  }
});

it('reads a compact preview list and fetches full detail for one exact-date security', async () => {
  vi.mocked(apiClient.get).mockResolvedValueOnce({ data: {
    status: 'completed', market: 'CN', trade_date: '2026-10-14', preview_time: '2026-10-14T06:00:00Z',
    table: { columns: ['code', 'name', 'rank', 'alpha_score'], feature_columns: ['return_20d', 'trend_resume'],
      rows: [['600519.SH', '贵州茅台', 1, 82.123456789, 0, false]] },
  } });
  const result = await trendFollowingApi.previewRanking('CN', 40);
  expect(result?.snapshots[0]).toMatchObject({ code: '600519.SH', alphaScore: 82.123456789,
    features: { return20D: 0, trendResume: false } });
  expect(result?.snapshots[0]).not.toHaveProperty('scoreBreakdown');
  expect(apiClient.get).toHaveBeenLastCalledWith('/api/v1/trend-following/preview/ranking', { params: { market: 'CN', trend_period: 40 } });
  vi.mocked(apiClient.get).mockResolvedValueOnce({ data: { latest: { features: { risk_sizing: { stop_price: 12.34 } } } } });
  const detail = await trendFollowingApi.previewDetail('600519.SH', 'CN', '2026-10-14', 40);
  expect(detail.latest.features.riskSizing?.stopPrice).toBe(12.34);
  expect(apiClient.get).toHaveBeenLastCalledWith('/api/v1/trend-following/preview/stocks/600519.SH', {
    params: { market: 'CN', trend_period: 40, trade_date: '2026-10-14' }, signal: undefined,
  });
});
