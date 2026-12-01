import type { SimulationAccount } from '@/api/cryptoStrategy';

export function simulationMetrics(item?: SimulationAccount, initial?: number) {
  const days = item?.started != null && item.evaluated != null && item.evaluated >= item.started
    ? (item.evaluated - item.started) / 86_400_000 : null;
  const equity = item?.equity;
  const pnl = equity != null && Number.isFinite(equity) && initial != null && initial > 0 ? equity - initial : null;
  const change = pnl == null || initial == null ? null : pnl / initial;
  // Use the same valuation timestamp for both equity and elapsed time, even when polling is delayed.
  const annual = days != null && days > 0 && change != null && change >= -1
    ? Math.expm1(Math.log1p(change) * 365 / days) : null;
  return { days, pnl, change, annual: annual != null && Number.isFinite(annual * 100) ? annual : null };
}

const signed = new Intl.NumberFormat('en-US', {
  minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: 'exceptZero',
});

export const signedValue = (value: number | null) => value == null ? '—' : signed.format(value);
export function percentage(value: number | null) {
  if (value == null) return '—';
  const pct = value * 100;
  return (Math.abs(pct) >= 1e6 ? (pct > 0 ? '+' : '') + pct.toExponential(2) : signed.format(pct)) + '%';
}

export const performanceTone = (v: number | null) => v == null || v === 0 ? '' : v > 0 ? 'text-market-up' : 'text-market-down';
