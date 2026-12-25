import type { StrategyResearch } from '@/api/cryptoStrategy';
import { performanceTone, signedValue } from './cryptoSimulation';

export function researchMetrics(r?: StrategyResearch | null) {
  if (!r) return [];
  const pct = (n?: number) => n == null ? '—' : n.toFixed(2) + '%';
  const pair = (a?: number, b?: number) => [a, b].map(n => n?.toFixed(2) ?? '—').join(' / ');
  const flexibleReturn = r.flexible_cagr_pct ?? r.cagr_pct;
  const fixedReturn = r.fixed_1x_cagr_pct ?? null;
  const drawdownColor = 'text-amber-700 dark:text-amber-400';
  const avg = r.flexible_avg_leverage;
  const max = r.flexible_max_leverage;
  return [
    { label: '灵活年化', value: signedValue(flexibleReturn) + '%', color: performanceTone(flexibleReturn) },
    { label: '灵活最大回撤', value: pct(r.flexible_max_dd_pct ?? r.max_dd_pct), color: drawdownColor },
    { label: '平均 / 最高杠杆', value: [avg == null ? '—' : avg.toFixed(2) + '×', max == null ? '—' : Math.round(max) + '×'].join(' / ') },
    { label: '固定 1× 年化', value: fixedReturn == null ? '—' : signedValue(fixedReturn) + '%', color: performanceTone(fixedReturn) },
    { label: '固定 1× 最大回撤', value: pct(r.fixed_1x_max_dd_pct), color: drawdownColor },
    { label: '历史最大回撤（灵活 / 固定）', value: [pct(r.historical_max_dd_pct?.flexible), pct(r.historical_max_dd_pct?.fixed_1x)].join(' / '), color: drawdownColor },
    ...(r.historical_cagr_pct == null ? [] : [
      { label: '5 年灵活年化', value: pct(r.historical_cagr_pct) },
      { label: '双倍成本年化', value: pct(r.double_cost_cagr_pct) },
      { label: '盘中保证金峰值', value: pct(r.intrabar_margin_pct) },
      { label: '强平次数（主期 / 5 年）', value: [r.flexible_liquidations ?? '—', r.historical_liquidations ?? '—'].join(' / ') },
    ]),
    ...(r.ew4_cagr_pct == null ? [] : [
      { label: '四策略等权年化 / 最大回撤', value: [pct(r.ew4_cagr_pct), pct(r.ew4_maxdd_pct)].join(' / ') },
      { label: '四策略等权 Sharpe / Calmar', value: pair(r.ew4_sharpe, r.ew4_calmar) },
      { label: '新策略最高日持仓重合度', value: pct(r.max_daily_hold_jaccard == null ? undefined : 100 * r.max_daily_hold_jaccard) },
      { label: '新策略最高日收益相关系数', value: r.max_daily_ret_corr?.toFixed(3) ?? '—' },
      { label: '平均持仓小时 / 日均交易次数', value: pair(r.avg_hold_hours, r.avg_daily_trades) },
    ]),
    { label: '灵活 Sharpe / Calmar', value: pair(r.sharpe, r.calmar) },
    { label: '固定 Sharpe / Calmar', value: pair(r.fixed_1x_sharpe, r.fixed_1x_calmar) },
  ];
}
