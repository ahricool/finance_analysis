import apiClient from './index';

export type Environment = 'paper' | 'live';
interface Period {
  environment: Environment; start: string; end: string | null;
  start_equity: number; end_equity: number | null; profit: number | null;
}
export interface StrategyResearch {
  cagr_pct: number; max_dd_pct: number; sharpe: number; calmar: number;
  eval_minutes: number; scope: string;
}
export interface Strategy {
  parameters?: {
    symbol: string; notional: string; stop_pct: string; max_loss: string; leverage_limit: number;
    portfolio?: boolean; eval_minutes?: number; max_gross_leverage?: number; top_k?: number;
    sl_r?: string; t1_trig_r?: string; t1_lock_r?: string; t2_trig_r?: string; trail_r?: string;
  };
  research?: StrategyResearch | null;
  key: string; name: string; description: string; backtest: number | null;
  paper: number | null; live: number | null; periods: Period[];
}
export interface Catalog { items: Strategy[]; selected: Record<Environment, string | null>; interval_seconds: number }
const path = '/api/v1/crypto/strategy';
export async function loadCatalog(): Promise<Catalog> { return (await apiClient.get(path)).data; }
export async function selectStrategy(env: Environment, strategy: string) {
  await apiClient.put(path + '/' + env, { strategy });
}
export const usdt = (value: number | null) => value == null ? '—' : Number(value).toFixed(2) + ' USDT';

export interface OpenSimulationPosition {
  symbol: string; quantity: number; entry: number; mark: number; unrealized: number; stage: number; units?: number | null; stop_price?: string | null;
}
export interface SimulationTrade {
  symbol?: string; stage?: number; units?: number | null;
  opened: number; closed: number | null; quantity: number; entry: number;
  exit: number | null; profit: number | null; reason: string | null;
}
export interface SimulationAccount {
  strategy: string; name: string; symbol: string; portfolio?: boolean;
  research?: StrategyResearch | null;
  status: string; started: number | null;
  evaluated: number | null; quote_time: number | null; price: number | null;
  realized: number | null; unrealized: number | null; equity: number | null;
  open_positions?: OpenSimulationPosition[];
  trades: SimulationTrade[];
}
export interface Simulation { initial_equity: number; items: SimulationAccount[] }
export async function loadSimulation(signal: AbortSignal): Promise<Simulation> {
  return (await apiClient.get('/api/v1/crypto/simulation', { signal })).data;
}
