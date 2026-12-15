import { describe, expect, it } from 'vitest';
import { positionMetrics, exitRows, scoreLabel, dailyPnl, recentTrades, planLabel } from '../stockStrategies';
import { adapt, type Detail } from '@/api/stockStrategies';
import { detail as raw } from '../../../e2e/fixtures/stockStrategies';
const detail = adapt<Detail>(raw);
describe('strategy display calculations', () => {
  it('uses previous NAV for daily P&L and avoids duplicating the latest fills', () => {
    const day = detail.latest!;
    expect(dailyPnl({ ...day, dailyReturn: .1 })).toBeCloseTo(100000);
    expect(dailyPnl({ ...day, dailyReturn: -1 })).toBeNull();
    const fill = day.payload.fills[0]!;
    const trades = recentTrades(day, [{ ...fill, tradeDate: day.tradeDate }, { ...fill, tradeDate: '2026-10-16' }]);
    expect(trades.map(t => t.tradeDate)).toEqual([day.tradeDate, '2026-10-16']);
    expect(planLabel(day, day.payload.plan.executionDate)).toContain('此前冻结计划');
    expect(scoreLabel(detail.strategy, { ...day.payload.plan.candidates[0]!, scoreLabel: '自算' })).toBe('自算');
  });
  it('uses account NAV for weight and position cost for floating return', () => {
    const pos = { ...detail.latest!.payload.positions['AAPL.US']!, stop: 198 };
    const metrics = positionMetrics(pos, 1100000);
    expect(metrics).toEqual({ value: 1100000, weight: 1, pnl: 100000, pnlPct: .1, stopDistance: .1 });
  });
  it('does not coerce missing values or invalid denominators to zero', () => {
    const pos = detail.latest!.payload.positions['AAPL.US']!;
    expect(positionMetrics({ ...pos, mark: NaN }, 0)).toEqual({ value: null, weight: null, pnl: null, pnlPct: null, stopDistance: null });
    expect(positionMetrics({ ...pos, entryPrice: 0, stop: -1 }, NaN)).toMatchObject({ weight: null, pnl: null, pnlPct: null, stopDistance: null });
  });
  it('merges pending exits without counting empty exit arrays as sales', () => {
    const day = structuredClone(detail.latest!);
    expect(exitRows(day)).toEqual([]);
    day.payload.positions['AAPL.US']!.pendingExit = ['卖出受阻'];
    day.payload.plan.exits['AAPL.US'] = ['卖出受阻', '收盘跌破MA20'];
    expect(exitRows(day)).toEqual([['AAPL.US', ['卖出受阻', '收盘跌破MA20']]]);
  });
  it('explains family-specific scores, including mixed stock and ETF scales', () => {
    const candidate = detail.latest!.payload.plan.candidates[0]!;
    expect(scoreLabel(detail.strategy, candidate)).toBe('MA20/MA50−1');
    expect(scoreLabel({ ...detail.strategy, family: 'hybrid' }, candidate)).toBe('Trend40');
    expect(scoreLabel({ ...detail.strategy, family: 'hybrid' }, { ...candidate, type: 'ETF' })).toContain('126日动量');
  });
});
