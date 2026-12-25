import Decimal from 'decimal.js';
import type { Row } from '@/api/paperTrade';

const Amount = Decimal.clone({ precision: 40 });

function amount(value: unknown) {
  if (typeof value === 'number' && Number.isFinite(value)) return new Amount(value);
  if (typeof value === 'string' && /^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(value)) return new Amount(value);
  return null;
}

function total(rows: Row[], field: string) {
  let sum = new Amount(0);
  for (const row of rows) {
    const value = amount(row[field]);
    if (!value) return null;
    sum = sum.plus(value);
  }
  return sum;
}

function averagePrice(rows: Row[], quantity: Decimal | null) {
  if (rows.length === 1) return amount(rows[0]!.price)?.toFixed() ?? null;
  if (!quantity?.gt(0)) return null;
  let value = new Amount(0);
  for (const row of rows) {
    const price = amount(row.price);
    const qty = amount(row.qty);
    if (!price || !qty?.gt(0)) return null;
    value = value.plus(price.times(qty));
  }
  return value.div(quantity).toDecimalPlaces(10).toFixed();
}

function fees(rows: Row[]) {
  const assets = new Map<string, Row[]>();
  for (const row of rows) {
    const asset = String(row.commissionAsset ?? '');
    if (!assets.has(asset)) assets.set(asset, []);
    assets.get(asset)!.push(row);
  }
  const parts = Array.from(assets, ([asset, fills]) => ({
    asset, value: total(fills, 'commission')?.toFixed() ?? null,
  }));
  return {
    // A multi-asset fee has no comparable scalar without a conversion rate.
    commission: parts.length === 1 ? parts[0]!.value : null,
    feeText: parts.map(({ asset, value }) => [value ?? '—', asset].filter(Boolean).join(' ')).join(' · '),
  };
}

/** Both account endpoints supply all fills newest first. Keep that order within and across groups. */
export function groupContractFills(rows: Row[]) {
  const groups = new Map<string, Row[]>();
  for (const [index, row] of rows.entries()) {
    // Exchange order IDs can exceed Number.MAX_SAFE_INTEGER and are scoped to one contract.
    const orderId = String(row.orderId ?? '').trim();
    const key = row.symbol && orderId && orderId !== '0'
      ? JSON.stringify([row.symbol, orderId, row.side, row.positionSide ?? 'BOTH'])
      : JSON.stringify(['fill', row.symbol, row.id ?? index]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(row);
  }
  return Array.from(groups, ([key, fills]) => {
    const first = fills[0]!;
    const quantity = total(fills, 'qty');
    return {
      key, fills, fillCount: fills.length, symbol: first.symbol, orderId: first.orderId,
      side: first.side, positionSide: first.positionSide, time: first.time,
      source: fills.every(f => f.source === first.source) ? first.source : 'MIXED',
      qty: quantity?.toFixed() ?? null, price: averagePrice(fills, quantity),
      realizedPnl: total(fills, 'realizedPnl')?.toFixed() ?? null,
      ...fees(fills),
    };
  });
}
