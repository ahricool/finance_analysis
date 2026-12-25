import apiClient from './index';

export type Environment = 'paper' | 'live';
interface Period {
  environment: Environment; start: string; end: string | null;
  start_equity: number; end_equity: number | null; profit: number | null;
}
interface Distribution { min: number; median: number; max: number; p10: number; p90: number }
interface ResearchWindow {
  trailing: { return_pct: number; max_dd_pct: number };
  rolling: { count: number; return_pct: Distribution; max_dd_pct: Distribution };
}
export type LeverageMode = 'fixed' | 'flexible';
export interface StrategyResearch {
  ew4_cagr_pct?: number; ew4_maxdd_pct?: number; ew4_sharpe?: number; ew4_calmar?: number;
  max_daily_ret_corr?: number; max_daily_hold_jaccard?: number;
  max_both_active_hold_jaccard?: number; max_same_day_buy_overlap?: number;
  avg_daily_trades?: number; avg_hold_days?: number; avg_hold_hours?: number;
  fixed_1x_cagr_pct?: number; fixed_1x_max_dd_pct?: number; fixed_1x_sharpe?: number; fixed_1x_calmar?: number;
  flexible_cagr_pct?: number; flexible_max_dd_pct?: number; flexible_avg_leverage?: number; flexible_max_leverage?: number;
  flexible_sharpe?: number; flexible_calmar?: number; flexible_liquidations?: number;
  historical_cagr_pct?: number; historical_liquidations?: number; double_cost_cagr_pct?: number;
  peak_margin_pct?: number; intrabar_margin_pct?: number; core_factors?: string[];
  historical_max_dd_pct?: Record<'fixed_1x' | 'flexible', number>;
  windows_3_5_10d?: Record<'fixed_1x' | 'flexible', Record<number, ResearchWindow>>;
  h2_oos_flexible_return_pct?: number; h2_oos_flexible_max_dd_pct?: number; asof_utc?: string;
  cagr_pct: number; max_dd_pct: number; sharpe: number; calmar: number;
  eval_minutes: number; scope: string;
}
export interface StrategyMetadata {
  declared_symbols?: string[];
  strategy_key: string;
  name: string;
  research_id: string;
  research_round: string;
  research_url?: string | null;
  category: string;
  direction: string;
  cadence: string;
  universe: string;
  exposure: string;
  summary: string;
}
export interface StrategyRule {
  key?: string;
  label: string;
  text: string;
}
export interface Strategy {
  selectable: boolean;
  declared_symbols?: string[];
  parameters?: {
    scope_symbol?: string; stop_pct?: string; max_loss?: string;
    portfolio?: boolean; eval_minutes?: number; max_gross_weight?: number; top_k?: number;
    sl_r?: string; t1_trig_r?: string; t1_lock_r?: string; t2_trig_r?: string; trail_r?: string;
  };
  research?: StrategyResearch | null;
  metadata?: StrategyMetadata | null;
  rules?: StrategyRule[];
  key: string; name: string; description: string; backtest: number | null;
  paper: number | null; live: number | null; periods: Period[];
}
export interface Catalog { items: Strategy[]; selected: Record<Environment, string | null>; interval_seconds: number }
const path = '/api/v1/crypto/strategy';
export async function loadCatalog(): Promise<Catalog> { return (await apiClient.get(path)).data; }
export type HistoricalStrategy = Pick<Strategy, 'key' | 'name' | 'declared_symbols' | 'description' | 'research' | 'backtest' | 'parameters' | 'metadata' | 'rules'>;
export async function loadBacktests(signal: AbortSignal): Promise<{items: HistoricalStrategy[]}> {
  return (await apiClient.get(path + '/backtests', { signal })).data;
}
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
  declared_symbols?: string[];
  description?: string;
  strategy: string; name: string; symbol: string; portfolio?: boolean;
  parameters?: Strategy['parameters'];
  metadata?: StrategyMetadata | null;
  rules?: StrategyRule[];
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

export interface LeverageBatch {
  request_id: string; leverage: number;
  items: { symbol: string; status: string; reason: string | null }[];
}
export interface ExecutionView {
  leverage_mode: LeverageMode; declared_symbols: string[];
  strategy_symbols: string[];
  leverage_batch: LeverageBatch | null;
  leverages: Record<string, number | null>;
  fresh: boolean;
  commands: { id: string; action: string; symbol: string; status: string; reason?: string;
    payload: { leverage_mode?: LeverageMode; leverage?: number; weight?: string }; created_at: string }[];
  target: { weight_scale?: string; gross_cap?: number; strategy: string; revision: number; targets: Record<string, {weight: string; leverage?: number; stop_price?: string; qty_revision?: number; flexible_eligible?: boolean}> } | null;
}
export interface CloseAllRequest {
  synced_at: string;
  positions: { symbol: string; position_side: string; amount: string }[];
}
export async function closeAllPositions(env: Environment, request: CloseAllRequest) {
  return (await apiClient.post<{ enabled: boolean; updated_at: string | null; liquidating: boolean }>(
    `/api/v1/crypto/${env}-trade/close-all`, { ...request, confirmed: true },
  )).data;
}

export async function loadExecution(env: Environment): Promise<ExecutionView> {
  return (await apiClient.get(`/api/v1/crypto/${env}-trade/execution`)).data;
}
export async function changeLeverage(env: Environment, leverage: number, symbols: string[], requestId: string): Promise<LeverageBatch> {
  return (await apiClient.post(`/api/v1/crypto/${env}-trade/leverage/batch`,
    { symbols, leverage, request_id: requestId })).data;
}

export async function changeLeverageMode(env: Environment, leverage_mode: LeverageMode): Promise<ExecutionView> {
  return (await apiClient.put(`/api/v1/crypto/${env}-trade/leverage/mode`, { leverage_mode })).data;
}

export interface StrategyPeriod {
  id: number;
  strategy: string;
  name: string;
  started_at: string;
  ended_at: string | null;
  as_of: string | null;
  start_equity: number;
  equity: number | null;
  profit: number | null;
  return_rate: number | null;
  annualized_return: number | null;
  max_drawdown: number | null;
  duration_seconds: number | null;
  holding_seconds: number | null;
  trade_count: number | null;
  trades_per_day: number | null;
}

export async function loadStrategyPeriods(env: Environment, signal: AbortSignal) {
  return (await apiClient.get<StrategyPeriod[]>(`/api/v1/crypto/${env}-trade/strategy-periods`, { signal })).data;
}
