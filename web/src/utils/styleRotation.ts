import { enumLabel } from '@/i18n/labels';
import { identity, type Value } from '@/types/styleRatios';
import type { Rotation, RotationAsset, Zone } from '@/types/styleRotation';

export const zoneName = (z: Zone | null) => (z ? enumLabel('rrg_' + z).zh : '—');
export const signed = (v: Value) => (v == null ? '—' : (v > 0 ? '+' : '') + v.toFixed(1));
export const weight = (v: Value) => (v == null ? '—' : Number((v * 100).toFixed(2)) + '%');
export function scoreText(v: Value) {
  if (v == null) return '—';
  const threshold = [20, 40, 60, 80].find((n) => v < n && Number(v.toFixed(1)) === n);
  if (threshold) return Number(v.toFixed(3)) === threshold ? '<' + threshold : v.toFixed(3);
  return v.toFixed(1);
}
export function migration(a: RotationAsset, i: number) {
  const before = a.previous[i],
    after = a.zone[i];
  return before && after && before !== after && before !== 'boundary' && after !== 'boundary'
    ? zoneName(before) + '→' + zoneName(after)
    : '';
}
export function issue(a: RotationAsset, i: number) {
  const reason = a.reason[i];
  return reason
    ? { asset: '标的缺数', benchmark: '基准缺数', both: '两侧缺数', history: '连续不足 71 日' }[reason] +
        ' · 最近有效点 ' +
        (a.lastValid[i] || '暂无')
    : '';
}
export function componentsAt(d: Rotation, i: number) {
  const legs = [d.meta.benchmark, ...d.assets.map((a) => a.leg)];
  return d.components
    .map((c) => {
      const pair = d.pairs.find((p) => p.pairKey === c.pairKey)!;
      const effective = c.effective[i],
        diff = c.weightDelta[i];
      const membership = diff && effective === 0 ? '退出' : diff && effective === diff ? '新增' : '';
      return {
        ...pair,
        legs: pair.signals.map((code) => identity(legs.find((l) => l.code === code)!)),
        direction: c.direction,
        weight: c.weight,
        change20: c.change20[i],
        change60: c.change60[i],
        score: c.score[i],
        contribution: c.contribution[i],
        delta5: c.delta5[i],
        effective,
        diff,
        membership,
        reason: c.reason[i] === 'gap' ? '当日双腿不全' : c.reason[i] ? '连续不足 62 日' : '',
      };
    })
    .sort(
      (a, b) =>
        (b.contribution == null ? -1 : Math.abs(b.contribution)) -
        (a.contribution == null ? -1 : Math.abs(a.contribution)),
    );
}
export type ComponentRow = ReturnType<typeof componentsAt>[number];

export function trail(a: RotationAsset, i: number, tail: number) {
  const points: number[][] = [];
  for (let j = i; j >= Math.max(0, i - tail + 1); j--) {
    const x = a.x[j],
      y = a.y[j];
    if (x == null || y == null) break;
    points.unshift([x, y]);
  }
  return points;
}
export function extent(assets: RotationAsset[], start: number, end: number, fit: boolean) {
  let x = fit ? 0.5 : 10,
    y = fit ? 0.5 : 5;
  for (const a of assets) {
    for (let i = Math.max(0, start); i <= end; i++) {
      x = Math.max(x, Math.abs((a.x[i] ?? 100) - 100) * 1.16);
      y = Math.max(y, Math.abs((a.y[i] ?? 100) - 100) * 1.16);
    }
  }
  return [x, y].map((n) => Math.ceil(n * 2) / 2);
}
