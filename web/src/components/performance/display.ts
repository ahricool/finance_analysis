import type { Series, Strategy, Trade } from '@/api/performance';
import { formatDateTime } from '@/utils/format';

export const environments: Record<string, string> = {
  all: '全部环境', simulation: '本地模拟', paper: 'Binance Demo', live: '真实交易', backtest: '研究回测',
};
const modes: Record<string, string> = { fixed: '固定', flexible: '灵活', unknown: '模式未知' };
export const contributionBasis = (s: Series) => s.environment === 'paper' || s.environment === 'live' ? '各仓首次开仓权益' : '参考本金';
export const version = (s: Series) => s.version === '未知' ? '版本未知' : s.version;
export const label = (s: Series) => [environments[s.environment], s.mode === 'fixed' && s.environment === 'backtest' ? '固定 1×' : modes[s.mode], s.period ? '#' + s.period : ''].filter(Boolean).join(' · ');
export const instrument = (t: Trade) => t.name ? t.symbol + ' - ' + t.name : t.symbol;
export const num = (v?: number | null, digits = 2) => v == null ? '—' : v.toLocaleString('zh-CN', { maximumFractionDigits: digits, minimumFractionDigits: Math.min(2, digits) });
export const pct = (v?: number | null) => v == null ? '—' : num(v * 100) + '%';
export const duration = (n: number) => n >= 86400 ? num(n / 86400) + ' 天' : n >= 3600 ? num(n / 3600) + ' 小时' : n >= 60 ? num(n / 60, 1) + ' 分钟' : num(n, 0) + ' 秒';
export const tradeFields = (t: Trade) => [
  ['开仓时间', formatDateTime(t.opened)], ['平仓时间', formatDateTime(t.closed)],
  ['开仓均价', num(t.entry, 8)], ['平仓价', num(t.exit, 8)],
  ['数量（绝对值）', num(Math.abs(t.quantity), 8)], ['持仓时间', duration(t.duration)],
  ['成交毛收益', num(t.gross, 6)], ['已实现收益', num(t.pnl, 6)],
  ...(t.capital != null ? [['开仓账户权益', num(t.capital)]] : []),
  ['单笔收益率', pct(t.rate)], ['利润捕获率', pct(t.capture)],
  ['MFE 最大浮盈', pct(t.mfe)], ['MAE 最大浮亏', pct(t.mae)],
  ['手续费', num(t.fee, 6)], ['资金费', num(t.funding, 6)], ['滑点（已含）', num(t.slippage, 6)],
  ['入场因子分', num(t.entry_score, 6)], ['因子分组', t.factor_bucket || '未知'],
  ['开仓杠杆', t.leverage ? t.leverage + '×' : '—'], ['市场环境', t.regime],
  ['方向', t.quantity > 0 ? '做多' : '做空'], ['开仓原因', t.entry_reason], ['退出原因', t.exit_reason],
];

/** Audited NAV returns are already percentage points. */
export function researchMetrics(strategy: Strategy) {
  const r = strategy.research;
  if (!r) return [];
  const contract = strategy.market === 'contract';
  const fields = [
    ['cagr_pct', contract ? '灵活年化' : '年化收益'], ['maxdd_pct', '最大回撤'],
    ['sharpe', 'Sharpe'], ['calmar', 'Calmar'],
    ['fixed_1x_cagr_pct', '固定 1× 年化'], ['fixed_1x_maxdd_pct', '固定 1× 回撤'],
    ['long_cagr_pct', contract ? '5 年灵活年化' : '15 年年化'], ['long_maxdd_pct', contract ? '5 年灵活回撤' : '15 年回撤'],
    ['t2_cagr_pct', 'T+2 年化'], ['t2_maxdd_pct', 'T+2 回撤'], ['double_cost_cagr_pct', '双倍成本年化'],
    ['u10_cagr_pct', 'U10 年化'], ['top5_removed_cagr_pct', '剔除前五年化'],
    ['ew4_cagr_pct', '等权四策略年化'], ['ew4_maxdd_pct', '等权四策略最大回撤'],
    ['ew4_sharpe', '等权四策略 Sharpe'], ['ew4_calmar', '等权四策略 Calmar'],
    ['max_daily_hold_jaccard', '新策略最高日持仓重合度'], ['max_both_active_hold_jaccard', '双方在仓时最高重合度'],
    ['max_daily_ret_corr', '新策略最高日收益相关系数'], ['max_same_day_buy_overlap', '新策略最高同日买入重合度'],
    ['avg_daily_trades', strategy.market === 'US' ? '日均成交笔数' : '日均交易次数'],
    ['avg_hold_sessions', '平均持有交易日'], ['final_nav', '期末净值（元）'],
    ['buys', '买入笔数'], ['etf_buys', 'ETF 买入笔数'], ['fills', '成交笔数'], ['closed_trades', '已平仓笔数'],
    ['ret_2022_pct', '2022 区间收益'], ['ret_2023_pct', '2023 收益'], ['ret_2024_pct', '2024 收益'],
    ['ret_2025_pct', '2025 收益'], ['ret_2026_pct', '2026 区间收益'],
    ['avg_hold_days', '平均持有自然日'], ['avg_hold_hours', '平均持有小时'],
    ['intrabar_margin_pct', '盘中保证金峰值'], ['liquidations', '主期强平次数'], ['long_liquidations', '5 年强平次数'],
  ] as const;
  const digits = (key: string) => {
    if (key.endsWith('liquidations') || ['buys', 'etf_buys', 'fills', 'closed_trades'].includes(key)) return 0;
    if (key === 'avg_daily_trades') return 4;
    if (key === 'max_daily_ret_corr' || key.endsWith('sharpe') || key.endsWith('calmar')) return 3;
    return 2;
  };
  return fields.flatMap(([key, title]) => r[key] == null ? [] : [{
    key, title, value: key.endsWith('_jaccard') || key.endsWith('_overlap')
      ? pct(r[key])
      : num(r[key], digits(key)) + (key.endsWith('_pct') ? '%' : ''),
  }]);
}
