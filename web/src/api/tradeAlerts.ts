import apiClient from './index';

export type TradeVenue = 'intraday' | 'paper' | 'live' | { strategy: string; market?: 'CN' | 'US' };

function path(venue: TradeVenue) {
  if (typeof venue === 'object') {
    const base = venue.market ? `stock-strategies/${venue.market}` : 'crypto/simulation';
    return `/api/v1/${base}/${encodeURIComponent(venue.strategy)}/trade-alerts`;
  }
  const base = venue === 'intraday' ? 'intraday-options' : `crypto/${venue}-trade`;
  return `/api/v1/${base}/trade-alerts`;
}

export async function readTradeAlerts(venue: TradeVenue) {
  return (await apiClient.get<{ enabled: boolean; editable: boolean }>(path(venue))).data;
}

export async function saveTradeAlerts(venue: TradeVenue, enabled: boolean) {
  return (await apiClient.put<{ enabled: boolean }>(path(venue), { enabled })).data;
}
