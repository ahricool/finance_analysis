import { expect, it } from 'vitest';
import { aggregateContracts } from '../periods';

it('aggregates UTC native candles and omits incomplete historical buckets', () => {
  const bars = Array.from({ length: 12 }, (_, i) => ({
    timestamp: i * 60000, open: 10 + i, close: 11 + i, high: 12 + i, low: 9 + i, turnover: 10, volume: 1,
  })).filter((_, i) => i !== 7);
  const result = aggregateContracts(bars, '5m', 11 * 60000 + 1000);
  expect(result.bars).toEqual([{ timestamp: 0, open: 10, high: 16, low: 9, close: 15, volume: 5, turnover: 50 }]);
  expect(result.current).toMatchObject({ timestamp: 600000, volume: 2 });
});

it('does not revive a stale or gapped preview and allows a contiguous live bucket before its forming minute arrives', () => {
  const base = Array.from({ length: 5 }, (_, i) => ({
    timestamp: i * 60000, open: 10, high: 12, low: 9, close: 11, turnover: 10, volume: 1, closed: true,
  }));
  expect(aggregateContracts(base.slice(0, 2), '5m', 2 * 60000 + 1000).current)
    .toMatchObject({ timestamp: 0, volume: 2, closed: false });
  expect(aggregateContracts([base[0]!, { ...base[1]!, closed: false }, base[2]!], '5m', 2 * 60000 + 1000).current).toBeNull();
  expect(aggregateContracts([base[0]!, base[2]!], '5m', 2 * 60000 + 1000).current).toBeNull();
  expect(aggregateContracts(base, '5m', 5 * 60000).bars).toHaveLength(1);
});
