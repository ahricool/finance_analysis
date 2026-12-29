import { expect, it } from 'vitest';
import { researchMetrics } from '../display';

it('separates R3_11 full NAV, EW4, overlap and closed trades', () => {
  const strategy = { key: 'cn_capitulation_mr_s1', market: 'CN', name: '全市场单仓超跌回归', symbols: [] };
  const research = {
    cagr_pct: 103.803587, maxdd_pct: -25.189800, sharpe: 1.994526, calmar: 4.120858,
    ew4_cagr_pct: 105.26877, max_daily_hold_jaccard: 0, max_same_day_buy_overlap: 0,
    max_daily_ret_corr: 0.150744, avg_daily_trades: 0.24532, etf_buys: 0, fills: 499, closed_trades: 249,
  };
  expect(researchMetrics({ ...strategy, research }).map(m => m.value)).toEqual([
    '103.80%', '-25.19%', '1.995', '4.121', '105.27%', '0.00%', '0.151', '0.00%', '0.2453', '0', '499', '249',
  ]);
  expect(researchMetrics({ ...strategy, research: { cagr_pct: 103.80 } })).toHaveLength(1);
});
