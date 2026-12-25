import { expect, it } from 'vitest';
import { groupContractFills } from '../contractFills';

const trade = {
  symbol: 'ETHUSDT', orderId: '12345678901234567890', side: 'SELL', positionSide: 'BOTH',
  qty: '0.1', price: '3000', realizedPnl: '-0.2', commission: '0.001', commissionAsset: 'USDT',
};

it('combines all fills before pagination and uses the latest fill time and exact decimal totals', () => {
  const trades = Array.from({ length: 138 }, (_, i) => ({ ...trade, id: String(i), time: 2000 - i }));
  const summaries = groupContractFills(trades);
  expect(summaries).toHaveLength(1);
  expect(summaries[0]).toMatchObject({
    qty: '13.8', price: '3000', time: 2000, realizedPnl: '-27.6', fillCount: 138,
    commission: '0.138', feeText: '0.138 USDT', orderId: trade.orderId, fills: trades,
  });
});

it('weights prices by quantity and keeps fees separate for different currencies', () => {
  const [group] = groupContractFills([
    { ...trade, qty: '0.3', commissionAsset: 'BNB' },
    { ...trade, price: '3001', realizedPnl: '0.3' },
  ]);
  expect(group).toMatchObject({
    qty: '0.4', price: '3000.25', realizedPnl: '0.1', commission: null, feeText: '0.001 BNB · 0.001 USDT',
  });
});

it('does not combine distinct order IDs, contracts, directions or fills without orders', () => {
  const groups = groupContractFills([
    trade, { ...trade, orderId: '12345678901234567891' }, { ...trade, symbol: 'XAUUSDT' },
    { ...trade, side: 'BUY' }, { ...trade, positionSide: 'LONG' },
    { ...trade, orderId: null, id: '7' }, { ...trade, orderId: null, id: '8' },
  ]);
  expect(groups).toHaveLength(7);
  expect(new Set(groups.map(g => g.key)).size).toBe(7);
});

it('leaves missing amounts blank rather than showing incomplete totals', () => {
  const [group] = groupContractFills([trade, { ...trade, price: null, realizedPnl: '', commission: undefined }]);
  expect(group).toMatchObject({ price: null, realizedPnl: null, commission: null, qty: '0.2' });
});
