import { describe, expect, it } from 'vitest';
import { toCamelCase } from '@/api/utils';
import type { RotationAsset, Rotation } from '@/types/styleRotation';
import { componentsAt, extent, migration, scoreText, trail } from '../styleRotation';

describe('public rotation replay', () => {
  const a = {
    x: [103, null, 101, 99, 102, 510],
    y: [99, null, 100, 101, 102, 750],
    previous: ['leading', 'weakening', null, 'boundary', 'improving', 'leading'],
    zone: ['weakening', null, 'boundary', 'improving', 'leading', 'leading'],
  } as RotationAsset;
  it('only counts adjacent non-boundary moves', () => {
    expect(a.zone.map((_, i) => migration(a, i))).toEqual(['领先→转弱', '', '', '', '改善→领先', '']);
  });
  it('keeps time order and stops at gaps or the cursor', () => {
    expect(trail(a, 4, 10)).toEqual([
      [101, 100],
      [99, 101],
      [102, 102],
    ]);
    expect(trail(a, 1, 5)).toEqual([]);
    expect(trail(a, 2, 5)).toEqual([[101, 100]]);
    expect(extent([a], 0, 4, false)).toEqual([10, 5]);
    expect(extent([a], 0, 5, true)[1]).toBeGreaterThan(650);
  });
  it('does not round into the next band', () => {
    expect(scoreText(39.99999)).toBe('<40');
    expect(scoreText(79.961)).toBe('79.961');
    expect(scoreText(80)).toBe('80.0');
    expect(scoreText(null)).toBe('—');
  });
  it('preserves preset keys and distinguishes exits, entries and reweighting', () => {
    const keys = ['cn_star_chinext_div', 'cn_growth_value', 'cn_div_large'];
    const d = toCamelCase<Rotation>({
      meta: { benchmark: { code: 'b', name: '基准' } },
      assets: [{ leg: { code: 'a', name: '成长' } }],
      pairs: keys.map((pair_key) => ({ pair_key, signals: ['a', 'b'] })),
      components: keys.map((pair_key, i) => ({
        pair_key,
        change20: [],
        change60: [],
        score: [],
        reason: [],
        effective: [[0, 0.2, 0.4][i]],
        contribution: [[null, 2, -3][i]],
        delta5: [1],
        weight_delta: [[-0.2, 0.2, 0.1][i]],
      })),
    });
    const rows = componentsAt(d, 0);
    expect(rows.map((r) => r.pairKey)).toEqual([...keys].reverse());
    expect(rows.map((r) => r.membership)).toEqual(['', '新增', '退出']);
    expect(rows[0].legs).toEqual(['a - 成长', 'b - 基准']);
  });
});
