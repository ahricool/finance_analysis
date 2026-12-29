import { identity, num, pct, type Detail, type HoldingPeriod, type Signal } from '@/types/styleRatios';
import { ratioLabels } from './styleRatioLabels';

export function ratioAnnotations(data: Detail, showTrades: boolean) {
  const names = ratioLabels(data.legs, data.rule);
  const byDay = new Map(data.points.map((p) => [p.day, p]));
  const segments = new Map<string, HoldingPeriod>();
  let cursor = 0;
  for (const interval of data.periods ?? []) {
    // On the next switch date the new closing allocation owns the tooltip.
    while (cursor < data.points.length && data.points[cursor].day < interval.start) cursor++;
    while (
      cursor < data.points.length &&
      (data.points[cursor].day < interval.end || (interval.ongoing && data.points[cursor].day === interval.end))
    ) {
      segments.set(data.points[cursor++].day, interval);
    }
  }
  const notes = new Map<string, string[]>();
  function add(day: string, ...lines: string[]) {
    notes.set(day, [...(notes.get(day) || []), ...lines]);
  }
  const markers = new Map<
    string,
    {
      name: string;
      symbol: string;
      symbolRotate: number;
      symbolSize: number;
      data: Array<[string, number]>;
      color: string;
    }
  >();
  function mark(name: string, day: string, level: number, symbol: string, color: string, rotate = 0, size = 11) {
    if (!markers.has(name))
      markers.set(name, { name, symbol, symbolRotate: rotate, symbolSize: size, color, data: [] });
    markers.get(name)?.data.push([day, level]);
  }
  function execution(e: Signal) {
    const point = e.executed && byDay.get(e.executed);
    if (!point) return e.status + ' · 计划 ' + (e.planned || '下一交易日');
    return '模拟成交 ' + e.executed + ' · ' + num(point.a) + ' / ' + num(point.b);
  }
  for (const e of data.events) {
    const action = names.actions[e.action];
    add(e.day, '确认' + action + ' · ' + e.reason, execution(e));
    if (e.executed && e.outcomes.length) {
      add(e.day, '执行后超额 · 百分点');
      for (let i = 0; i < e.outcomes.length; i += 2)
        add(
          e.day,
          e.outcomes
            .slice(i, i + 2)
            .map(
              (o) =>
                o.horizon +
                '日 ' +
                (o.excess == null ? o.status : pct(o.excess, '')) +
                (o.status === '均亏损' ? ' 均亏' : ''),
            )
            .join('   '),
        );
    }
    const toDenominator = e.action === 'B';
    const stage = e.action === 'stop' || e.action === 'half';
    const missed = e.status.startsWith('未执行');
    mark(
      missed ? '未执行' : action,
      e.day,
      e.ratio,
      missed ? 'emptyCircle' : stage ? 'diamond' : 'triangle',
      missed ? '#8794a8' : stage ? '#9c65dd' : toDenominator ? '#ce741a' : '#326bdb',
      !missed && toDenominator ? 180 : 0,
    );
    if (e.executed) {
      const value = byDay.get(e.executed)?.ratio;
      add(e.executed, action + ' · 确认 ' + e.day, execution(e));
      if (showTrades && value != null) mark('模拟成交', e.executed, value, 'circle', '#059987', 0, 8);
    }
  }
  function tooltip(day: string) {
    const p = byDay.get(day);
    if (!p) return '';
    const interval = segments.get(day);
    const history = interval
      ? [
          '整段 · ' + names.holding(interval.side) + '  ' + interval.days + ' 个交易日',
          interval.start + ' 至 ' + interval.end + (interval.ongoing ? '（持有中）' : ''),
          ...(interval.gap
            ? ['区间有缺口，绩效不可用']
            : [
                '模拟收益 ' + pct(interval.total) + '   回撤 ' + pct(interval.drawdown),
                ...(interval.opposite == null
                  ? []
                  : ['对侧 ' + pct(interval.opposite) + '   超额 ' + pct(interval.excess, ' pp')]),
              ]),
        ]
      : [];
    return [
      day,
      ...data.legs.map((l, j) => identity(l) + '  ' + num(j ? p.b : p.a)),
      '比值 ' + num(p.ratio, 6) + '   1 年位置 ' + pct(p.rank1).replace('+', ''),
      '下轨 ' + num(p.lower) + '   上轨 ' + num(p.upper),
      ...(data.rule === 'staged' ? ['停投线 ' + num(data.config.stop)] : []),
      names.weights(p.weights),
      ...(notes.get(day) || []),
      ...history,
    ].join('\n');
  }
  return { markers: [...markers.values()], tooltip };
}
