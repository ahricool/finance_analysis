import apiClient from './index';

function preferencePath(symbol: string, contract: boolean) {
  const code = encodeURIComponent(symbol);
  return contract ? `/api/v1/crypto/contracts/${code}/opportunity-alert` : `/api/v1/market-data/opportunity-alert/${code}`;
}

export async function fetchOpportunityAlert(symbol: string, signal: AbortSignal, contract: boolean) {
  const { data } = await apiClient.get<{ enabled: boolean }>(preferencePath(symbol, contract), { signal });
  return data;
}

export async function saveOpportunityAlert(symbol: string, enabled: boolean, contract: boolean) {
  const { data } = await apiClient.put<{ enabled: boolean }>(preferencePath(symbol, contract), { enabled });
  return data;
}
