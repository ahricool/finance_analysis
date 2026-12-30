import apiClient from './index';
import { toCamelCase } from './utils';
import type { Card, Detail, Performance, Edit, Market } from '@/types/styleRatios';
import type { HistoryWindow, Rotation } from '@/types/styleRotation';
const base = '/api/v1/style-ratios';
const pair = (key: string) => base + '/pairs/' + encodeURIComponent(key);
async function read<T>(url: string, params: Record<string, string | undefined>, signal: AbortSignal) {
  const { data } = await apiClient.get(url, { params, signal });
  return toCamelCase<T>(data);
}
export const ratios = {
  rotation: (market: Market, date: string, window: HistoryWindow, signal: AbortSignal) =>
    read<Rotation>(base + '/rotation', { market, as_of: date || undefined, window }, signal),
  overview: (market: Market, date: string, signal: AbortSignal) =>
    read<{ target: string; items: Card[] }>(base + '/overview', { market, as_of: date || undefined }, signal),
  detail: (key: string, rule: string, date: string, signal: AbortSignal) =>
    read<Detail>(pair(key), { rule, as_of: date || undefined }, signal),
  performance: (key: string, date: string, start: string, signal: AbortSignal) =>
    read<Performance>(pair(key) + '/performance', { as_of: date || undefined, start: start || undefined }, signal),
  async save(body: Edit, key?: string) {
    const { data } = key ? await apiClient.patch(pair(key), body) : await apiClient.post(base + '/pairs', body);
    return toCamelCase<{ key: string; taskId: string }>(data);
  },
  remove: (key: string) => apiClient.delete(pair(key)),
  prefer: (key: string, body: { favorite?: boolean; rule?: string; subscribed?: boolean }) =>
    apiClient.put(pair(key) + '/preferences', body),
  async run(market: Market, key?: string, start?: string, end?: string) {
    const { data } = await apiClient.post(base + '/run', { market, key, start: start || null, end: end || null });
    return toCamelCase<{ taskId: string }>(data);
  },
};
