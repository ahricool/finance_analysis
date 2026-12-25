import { expect, it } from 'vitest';
import { researchMetrics } from '../display';

it('distinguishes the EW4 portfolio, overlap ratios, correlation and individual results', () => {
  const strategy = { key: 'us_non_ndx_gap_drift_s3', market: 'US', name: '跳空漂移', symbols: [] };
  const research = {
    cagr_pct: 42.54, ew4_cagr_pct: 77.57, max_daily_hold_jaccard: 0.0334,
    max_same_day_buy_overlap: 0, max_daily_ret_corr: 0.519, avg_daily_trades: 0.2137,
  };
  expect(researchMetrics({ ...strategy, research }).map(m => m.value))
    .toEqual(['42.54%', '77.57%', '3.34%', '0.52', '0.00%', '0.21']);
  expect(researchMetrics({ ...strategy, research: { cagr_pct: 42.54 } })).toHaveLength(1);
});
