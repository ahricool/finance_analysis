export type Market = 'CN' | 'US';
export const labels: Record<string, string> = {
  fixed: '固定线逆向',
  reverse: '分位逆向',
  momentum: '分位顺势',
  trend: '均线趋势',
  staged: '分批定投',
  equal: '初始各半',
};
export type Value = number | null;
export interface Leg {
  styleName: string;
  code: string;
  name: string;
  source: string;
  first: string | null;
  last: string | null;
  gaps: number;
}
export interface Point {
  day: string;
  a: Value;
  b: Value;
  normA: Value;
  normB: Value;
  raw: Value;
  ratio: Value;
  lower: Value;
  upper: Value;
  line: Value;
  reason: string;
  direction: string | null;
  stage: string;
  side: string | null;
  progress: number;
  remaining: number;
  distance: Value;
  distancePct: Value;
  weights: number[] | null;
  nav: Value;
  rank1: Value;
  rank3: Value;
  rank5: Value;
  change1: Value;
  change5: Value;
  change20: Value;
  change60: Value;
  ma20: Value;
  ma60: Value;
  ma120: Value;
  ma250: Value;
  p20: Value;
  p50: Value;
  p80: Value;
}
export interface Config {
  market: Market;
  name: string;
  category: string;
  description: string;
  rule: string;
  rules: string[];
  confirm: number;
  lower: Value;
  upper: Value;
  stop: Value;
  signals: string[];
}
export interface Card {
  key: string;
  config: Config;
  private: boolean;
  favorite: boolean;
  subscribed: boolean;
  rule: string;
  target: string;
  actual: string | null;
  issue: string | null;
  updated: string | null;
  current: Point | null;
  legs: Leg[];
  spark: Value[];
  version: string | null;
}
export interface Outcome {
  horizon: number;
  end: string | null;
  a: Value;
  b: Value;
  excess: Value;
  status: string;
}
export interface Signal {
  day: string;
  planned: string | null;
  executed: string | null;
  ratio: number;
  lower: number;
  upper: number;
  reason: string;
  action: string;
  status: string;
  outcomes: Outcome[];
}
export interface Group {
  side: string;
  horizon: number;
  count: number;
  winRate: Value;
  average: Value;
  median: Value;
  worst: Value;
}
export interface Stats {
  switches: number;
  cycles: number;
  openCycle: boolean;
  leadingPartial: boolean;
  averageHold: Value;
  buys: number;
  weights: number[] | null;
}
export interface HoldingPeriod {
  side: 'A' | 'B' | 'cash' | 'equal';
  start: string;
  end: string;
  days: number;
  ongoing: boolean;
  gap: boolean;
  total: Value;
  opposite: Value;
  excess: Value;
  drawdown: Value;
}
export interface ChartFocus {
  start: string;
  end?: string;
}
export interface Detail extends Card {
  periods: HoldingPeriod[];
  points: Point[];
  events: Signal[];
  groups: Group[];
  stats: Stats;
}
export interface Metric extends Stats {
  rule: string;
  curve: Value[];
  parameter: Value;
  annual: Value;
  total: Value;
  drawdown: Value;
  peak: string | null;
  trough: string | null;
  delta: Value;
}
export interface Performance {
  version: string;
  start: string | null;
  days: string[];
  warmup: number;
  fee: number;
  rows: Metric[];
  sensitivity: Metric[];
  reason: string | null;
}
export interface Edit {
  market: Market;
  name: string;
  a: string;
  b: string;
  rule: string;
  lower: Value;
  upper: Value;
  stop: Value;
  confirm: number;
}
export const num = (v?: Value, precision = 4) => (v == null ? '—' : v.toFixed(precision));
export const pct = (v?: Value, suffix = '%') => (v == null ? '—' : (v > 0 ? '+' : '') + (100 * v).toFixed(2) + suffix);
export const tone = (v?: Value) => (v && v > 0 ? 'text-market-up' : v && v < 0 ? 'text-market-down' : '');
export const identity = (leg: Leg) => leg.code + ' - ' + leg.name;
export const options = (keys: string[]) => keys.map((value) => ({ value, label: labels[value] || value }));

export function rangeStart(last: string, range: string) {
  return range === 'all' ? '' : String(Number(last.slice(0, 4)) - parseInt(range)) + last.slice(4);
}
