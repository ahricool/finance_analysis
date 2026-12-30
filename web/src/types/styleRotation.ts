import type { Leg, Market, Value } from './styleRatios';

export const windows = { '3m': '3月', '1y': '1年', '3y': '3年', '5y': '5年', all: '全部' } as const;
export type HistoryWindow = keyof typeof windows;
export type Zone = 'leading' | 'weakening' | 'lagging' | 'improving' | 'boundary';
export interface RotationAsset {
  leg: Leg;
  category: 'equity' | 'gold' | 'long_treasury' | 'mid_treasury' | 'credit';
  firstPoint: string | null;
  x: Value[];
  y: Value[];
  zone: (Zone | null)[];
  previous: (Zone | null)[];
  duration: Value[];
  dx: Value[];
  dy: Value[];
  own: Value[];
  excess: Value[];
  reason: ('asset' | 'benchmark' | 'both' | 'history' | null)[];
  lastValid: (string | null)[];
}
export interface RotationPair {
  pairKey: string;
  name: string;
  signals: [string, string];
}
export interface RiskComponent {
  pairKey: string;
  direction: -1 | 1;
  weight: number;
  change20: Value[];
  change60: Value[];
  score: Value[];
  effective: Value[];
  contribution: Value[];
  delta5: Value[];
  weightDelta: Value[];
  reason: ('gap' | 'history' | null)[];
}
export interface RiskSeries {
  score: Value[];
  state: ('strong_defense' | 'defense' | 'neutral' | 'attack' | 'strong_attack' | null)[];
  coverage: number[];
  count: number[];
  reason: ('count' | 'coverage' | null)[];
  benchmarkIndex: Value[];
  benchmark20: Value[];
  delta1: Value[];
  delta5: Value[];
  delta20: Value[];
  changed1: (boolean | null)[];
  changed5: (boolean | null)[];
  changed20: (boolean | null)[];
}
export interface Rotation {
  meta: {
    market: Market;
    target: string;
    visibleFrom: string;
    offset: number;
    window: HistoryWindow;
    benchmark: Leg;
    lastValid: string | null;
    rrgVersion: string;
    riskVersion: string;
    dataVersion: string;
  };
  sessions: string[];
  assets: RotationAsset[];
  pairs: RotationPair[];
  components: RiskComponent[];
  risk: RiskSeries;
}
