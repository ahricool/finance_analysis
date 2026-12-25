import apiClient from './index';
import type { OpportunityBranch } from './intradayOptions';

export type AlertKind = Exclude<OpportunityBranch['kind'], 'opening_breakout'>;
type AlertPreferences = { enabled_kinds: AlertKind[] };

function preferencePath(symbol: string, contract: boolean) {
  const code = encodeURIComponent(symbol);
  return contract ? `/api/v1/crypto/contracts/${code}/opportunity-alert` : `/api/v1/market-data/opportunity-alert/${code}`;
}

export async function fetchOpportunityAlert(symbol: string, signal: AbortSignal, contract: boolean) {
  const { data } = await apiClient.get<AlertPreferences>(preferencePath(symbol, contract), { signal });
  return data;
}

export async function saveOpportunityAlert(symbol: string, kind: AlertKind, enabled: boolean, contract: boolean) {
  const { data } = await apiClient.put<AlertPreferences>(preferencePath(symbol, contract), { kind, enabled });
  return data;
}

export interface OpportunityTracking {
  as_of: string | null;
  direction: 'bullish' | 'bearish' | null;
  entry: number | null;
  stop: number | null;
  opened_at: string | null;
  event_at: string | null;
  action: string | null;
  exit: { direction: 'bullish' | 'bearish'; reason: string; at: string } | null;
  signals: { kind: OpportunityBranch['kind']; direction: 'bullish' | 'bearish'; status: string }[];
}

export async function fetchOpportunityTracking(signal: AbortSignal) {
  const { data } = await apiClient.get<{ items: Record<string, OpportunityTracking> }>(
    '/api/v1/market-data/opportunity-tracking', { signal },
  );
  return data.items;
}
