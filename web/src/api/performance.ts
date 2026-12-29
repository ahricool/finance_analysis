import apiClient from './index';

export interface StrategyFactor { key: string; name: string; market: string; category: string; formula: string }
export interface DateRange { start: string; end: string }
export interface Strategy {
  market: string; key: string; name: string; symbols: string[];
  research_id?: string | null; research_url?: string | null; research?: Record<string, number> | null; core_factors?: string[];
  factors?: StrategyFactor[]; backtest_range?: DateRange | null;
}
type Amount = number | null;
interface Costs { gross: number; pnl: number; fee: Amount; funding: Amount; slippage: Amount; duration: number; mfe: Amount; mae: Amount; capture: Amount }
export interface Trade extends Costs {
  entry_score?: Amount; factor_bucket?: string;
  symbol: string; name: string | null; opened: string; closed: string; quantity: number; entry: number;
  exit: number; rate: number; capital?: Amount; leverage: Amount; entry_reason: string; exit_reason: string; regime: string;
}
interface Quality extends Costs {
  count: number; win_rate: number; profit_factor: Amount; payoff: Amount; expectancy: number;
  loss_streak: number; mfe_count: number; mae_count: number; capture_count: number;
}
export interface Group extends Quality { dimension: string; label: string; contribution: Amount }
export interface Series extends Quality {
  environment: string; version: string; mode: string; period: Amount; start: string; end: string;
  base: Amount; rate: Amount; cagr: Amount; max_drawdown: Amount; sharpe: Amount; calmar: Amount; cost_drag: Amount;
  curve: { time: string; pnl: number; nav: Amount; drawdown: Amount }[];
  groups: Group[]; trades: Trade[];
}
export interface Report { currency: string; environments: string[]; reports: Series[]; warnings: string[] }
export const performanceApi = {
  async catalog(signal?: AbortSignal) { return (await apiClient.get<Strategy[]>('/api/v1/performance/strategies', { signal })).data; },
  async report(params: { market: string; key: string; environment: string; start: string; end: string; symbol: string },
    signal: AbortSignal) { return (await apiClient.get<Report>('/api/v1/performance', { params, signal })).data; },
};
