import apiClient from './index';
import type { Environment } from './cryptoStrategy';

export interface EquityPoint { time: string; equity: string | null }
export interface StrategySwitch {
  id: number;
  time: string;
  equity: string;
  from_name: string;
  to_name: string;
}
export interface EquityHistory { points: EquityPoint[]; total: number }
export interface EquityRange { start?: string; end?: string }

export async function fetchAccountEquity(environment: Environment, params: EquityRange, signal: AbortSignal) {
  return (await apiClient.get<EquityHistory>(`/api/v1/crypto/${environment}-trade/equity`, { params, signal })).data;
}
