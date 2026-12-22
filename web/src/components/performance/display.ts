import type { Series, Trade } from '@/api/performance';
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
