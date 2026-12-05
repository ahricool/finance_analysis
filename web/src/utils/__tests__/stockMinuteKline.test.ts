import { describe, expect, it } from 'vitest';
import type { IntradayBar } from '@/api/intradayMarket';
import { aggregateStockMinutes } from '../stockMinuteKline';

const minute = 60_000;
const rows = (start: string, count: number, overrides: Partial<IntradayBar> = {}) =>
  Array.from({ length: count }, (_, i): IntradayBar => ({
    timestamp: Date.parse(start) + i * minute, open: 100 + i, high: 102 + i,
    low: 99 + i, close: 101 + i, volume: 2, turnover: 200,
    confirmed: true, partial: false, sampled: false, sampleCount: 1,
    tradeSession: 'regular', ...overrides,
  }));
describe('stock minute aggregation', () => {
  it.each(['5m', '15m', '1h'] as const)('aggregates exact %s windows and retains null turnover', period => {
    const size = { '5m': 5, '15m': 15, '1h': 60 }[period];
    const input = rows('2026-12-01T15:00:00Z', size);
    input[1]!.turnover = null;
    const { bars, current } = aggregateStockMinutes(input, period, 'US', input[0]!.timestamp + size * minute);
    expect(bars).toHaveLength(1);
    expect(bars[0]).toMatchObject({ timestamp: input[0]!.timestamp, open: 100, high: 101 + size,
      low: 99, close: 100 + size, volume: 2 * size, turnover: null, confirmed: true });
    expect(input[0]!.volume).toBe(2);
    expect(current).toBeNull();
  });
  it('clips CN hourly buckets at opening and lunch without filling missing minutes', () => {
    const morning = rows('2026-12-01T01:30:00Z', 120);
    const afternoon = rows('2026-12-01T05:00:00Z', 120);
    const result = aggregateStockMinutes([...morning, ...afternoon], '1h', 'CN', Date.parse('2026-12-01T07:00:00Z'));
    expect(result.bars.map(b => [new Date(b.timestamp).toISOString(), b.volume])).toEqual([
      ['2026-12-01T01:30:00.000Z', 60], ['2026-12-01T02:00:00.000Z', 120],
      ['2026-12-01T03:00:00.000Z', 60], ['2026-12-01T05:00:00.000Z', 120], ['2026-12-01T06:00:00.000Z', 120],
    ]);
  });
  it.each(['2026-07-01T13:30:00Z', '2026-12-01T14:30:00Z'])('follows US market open across DST: %s', start => {
    const input = rows(start, 30);
    const { bars } = aggregateStockMinutes(input, '1h', 'US', Date.parse(start) + 30 * minute);
    expect(bars).toHaveLength(1);
    expect(bars[0]).toMatchObject({ timestamp: Date.parse(start), volume: 60, confirmed: true });
  });
  it('drops gapped history or incomplete source bars and retains only a contiguous live preview', () => {
    const input = rows('2026-12-01T15:00:00Z', 12).filter((_, i) => i !== 1);
    input.find(b => b.timestamp === Date.parse('2026-12-01T15:06:00Z'))!.partial = true;
    input.at(-1)!.confirmed = false;
    const now = Date.parse('2026-12-01T15:11:30Z');
    const result = aggregateStockMinutes(input, '5m', 'US', now);
    expect(result.bars).toEqual([]);
    expect(result.current).toMatchObject({ timestamp: Date.parse('2026-12-01T15:10:00Z'), volume: 4, confirmed: false });
    expect(aggregateStockMinutes(input.slice(0, -1), '5m', 'US', now + minute).current).toBeNull();
    expect(aggregateStockMinutes(input.filter(b => b.timestamp !== Date.parse('2026-12-01T15:10:00Z')), '5m', 'US', now).current).toBeNull();
  });
});
