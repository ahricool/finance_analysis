import apiClient from './index';

export type Value = number | null;
export interface Factor {
  strategies?: string[];
  key: string; name: string; version: number; description: string; category: string;
  mode: 'cross' | 'time'; formula: string; params: Record<string, number>; inputs: string[]; markets: string[];
}
export interface Metric {
  horizon: number; ic: Value; rank_ic: Value; icir: Value; positive: Value; periods: number;
  eligible: number; paired: number; spread: Value; net: Value; turnover: Value;
  regimes: Record<string, Value>; curve: { day: string; ic: Value; groups: Value[] }[];
}
interface Account {
  total: number; drawdown: number; blocked: number; remaining: number; stale: number;
  ledger: { day: string; nav: number; turnover: number; cost: number; positions: number }[];
}
export interface Finding {
  ndx?: { train: Metric[]; test: Metric[] } | null;
  key: string; members: string[]; train: Metric[]; test: Metric[]; conclusion: string;
  simulation?: { train: Account; test: Account; stress: number; neighbors: number[] } | null;
}
export interface Comparison {
  keys: string[]; matrix: Value[][]; trials: {
    keys: string[]; gain: Value; correlation: Value; selected: boolean; reason: string; rank_ic: Value;
  }[];
}
interface Summary { created: string; id: string; failure: string | null }
export interface Library {
  catalog: Factor[]; history: Summary[]; more: boolean;
  record: Summary & {
    market: string; digest?: string; catalog: Factor[]; environment: Record<string, string>;
    plan: { hypothesis: string; start: string; split: string; horizons: number[]; cost: number; params: Record<string, Record<string, number>> };
    result?: {
      audit: { first: string; last: string; observed: number; sessions: number; symbol_count: number;
        sources: Record<string, number>; missing: string[]; warnings: string[] };
      correlation: Comparison; items: Finding[]; warning: string; benchmark: { train: Account; test: Account };
    } | null;
  };
}
export async function fetchLibrary(market: string, offset: number, run?: string) {
  return (await apiClient.get<Library>('/api/v1/factors', { params: { market, offset, run } })).data;
}
