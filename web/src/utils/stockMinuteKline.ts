import type { IntradayBar } from '@/api/intradayMarket';
import type { MinuteKlinePeriod } from './stockKline';

const minute = 60_000;
type Market = 'CN' | 'HK' | 'US';
const sizes = { '1m': 1, '5m': 5, '15m': 15, '1h': 60 };
const clocks = Object.fromEntries(Object.entries({
  CN: 'Asia/Shanghai', HK: 'Asia/Hong_Kong', US: 'America/New_York',
}).map(([market, timeZone]) => [market, new Intl.DateTimeFormat('en-GB', {
  timeZone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})])) as Record<Market, Intl.DateTimeFormat>;

/** Clock-aligned buckets clipped to exchange session boundaries (not display timezone). */
function bounds(bar: IntradayBar, market: Market, size: number): [number, number] {
  const [hour, min] = clocks[market].format(bar.timestamp).split(':').map(Number);
  const local = hour! * 60 + min!;
  const sessions = market === 'CN' ? [[570, 690], [780, 900]]
    : market === 'HK' ? [[570, 720], [780, 960]]
      : [[0, 240], [240, 570], [570, 960], [960, 1200], [1200, 1440]];
  const session = sessions.find(([start, end]) => local >= start! && local < end!);
  const rounded = Math.floor(local / size) * size;
  const start = Math.max(rounded, session?.[0] ?? rounded);
  const end = Math.min(rounded + size, session?.[1] ?? rounded + size);
  return [bar.timestamp + (start - local) * minute, bar.timestamp + (end - local) * minute];
}

/** No missing-minute fabrication; incomplete historical buckets are omitted.
 * The most recent contiguous in-progress bucket may be rendered as a preview.
 */
export function aggregateStockMinutes(rows: readonly IntradayBar[], period: MinuteKlinePeriod, market: Market, now: number) {
  if (period === '1m') return { bars: rows.filter(b => b.confirmed), current: rows.find(b => !b.confirmed) ?? null };
  const size = sizes[period];
  const bars: IntradayBar[] = [];
  let group: IntradayBar | undefined;
  let expected = 0;
  let groupEnd = 0;
  for (const row of [...rows].sort((a, b) => a.timestamp - b.timestamp)) {
    const [start, end] = bounds(row, market, size);
    if (row.partial || (!row.confirmed && row.timestamp + minute <= now)) {
      group = undefined;
      continue;
    }
    if (row.timestamp === start) group = { ...row, confirmed: false };
    else if (group?.timestamp === start && row.timestamp === expected &&
      group.tradeSession === row.tradeSession) {
      group.high = Math.max(group.high, row.high);
      group.low = Math.min(group.low, row.low);
      group.close = row.close;
      group.volume += row.volume;
      group.turnover = group.turnover == null || row.turnover == null ? null : group.turnover + row.turnover;
    } else group = undefined;
    expected = row.timestamp + minute;
    groupEnd = end;
    if (!group) continue;
    if (expected === end && end <= now && row.confirmed) {
      group.confirmed = true;
      bars.push(group);
    }
  }
  const current = group && !group.confirmed && group.timestamp <= now && now < groupEnd &&
    expected >= Math.floor(now / minute) * minute ? group : null;
  return { bars, current };
}
