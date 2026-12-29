import type { Component } from 'vue';
import {
  Banknote,
  Bell,
  Bitcoin,
  Building2,
  CalendarDays,
  ChartCandlestick,
  ChartNoAxesCombined,
  ClipboardList,
  ClipboardCheck,
  ListChecks,
  Combine,
  Crosshair,
  Flame,
  Globe2,
  LayoutDashboard,
  LayoutGrid,
  LockKeyhole,
  RefreshCcw,
  Sigma,
  FlaskConical,
  Star,
  Target,
  TrendingUp,
  UserRound,
  Wallet,
  Zap,
} from 'lucide-vue-next';

export type NavDestination = {
  key: string;
  label: string;
  to: string;
  icon: Component;
  activePathPrefix?: string;
  exact?: boolean;
  adminOnly?: boolean;
};

export type MainNavItem = NavDestination & {
  children?: NavDestination[];
};

export const marketNavItems: NavDestination[] = [
  { key: 'watch-list', label: '自选股', to: '/market/watch-list', icon: Star },
  { key: 'holdings', label: '投资组合', to: '/market/holdings', icon: Wallet },
  { key: 'holdings-review', label: '持仓复盘', to: '/market/holdings-review', icon: ClipboardCheck },
  { key: 'intraday-options', label: '日内期权交易', to: '/market/intraday-options', icon: Zap },
  { key: 'heatmap', label: '热力图', to: '/market/heatmap', icon: LayoutGrid },
  { key: 'style-ratios', label: '风格比值', to: '/market/style-ratios', icon: ChartNoAxesCombined },
];

export const researchNavItems: NavDestination[] = [
  { key: 'options-intelligence', label: '期权情报', to: '/research/options-intelligence', icon: ChartNoAxesCombined },
  { key: 'intraday-confirmation', label: '盘中确认', to: '/research/intraday-confirmation', icon: Crosshair },
  { key: 'signal-center', label: '信号中心', to: '/research/signal-center', icon: Target },
  { key: 'confluence', label: '多信号共振', to: '/research/confluence', icon: Combine },
  {
    key: 'etf-rotation',
    label: 'ETF 动量轮动',
    to: '/research/etf-rotation',
    icon: RefreshCcw,
  },
  {
    key: 'trend-following',
    label: '趋势跟踪',
    to: '/research/trend-following',
    icon: TrendingUp,
  },
  { key: 'industry-strength', label: '行业强度', to: '/research/industry-strength', icon: Building2 },
  { key: 'dragon-tiger-flow', label: '龙虎榜资金流向', to: '/research/dragon-tiger-flow', icon: Banknote },
  { key: 'market-sentiment', label: '市场情绪', to: '/research/market-sentiment', icon: Flame },
  { key: 'macro', label: '宏观数据', to: '/research/macro', icon: Globe2 },
  {
    key: 'quant',
    label: '量化研究',
    to: '/research/quant',
    icon: Sigma,
    activePathPrefix: '/research/quant',
  },
];

export const strategyNavItems: NavDestination[] = [
  { key: 'strategies', label: '策略模拟', to: '/strategies', icon: FlaskConical },
  { key: 'performance', label: '绩效分析', to: '/strategies/performance', icon: ChartNoAxesCombined },
  { key: 'factor-library', label: '因子库', to: '/strategies/factors', icon: Sigma },
];

export const cryptoNavItems: NavDestination[] = [
  { key: 'crypto-contracts', label: '合约行情', to: '/crypto/contracts', icon: Bitcoin },
  { key: 'crypto-paper-trade', label: 'Paper Trade', to: '/crypto/paper-trade', icon: FlaskConical, adminOnly: true },
  { key: 'crypto-live-trade', label: 'Live Trade', to: '/crypto/live-trade', icon: Wallet, adminOnly: true },
  { key: 'crypto-simulation', label: '策略模拟', to: '/crypto/simulation', icon: ChartNoAxesCombined },
  { key: 'crypto-strategy', label: 'Strategy', to: '/crypto/strategy', icon: Sigma, adminOnly: true },
];

export const taskNavItems: NavDestination[] = [
  { key: 'scheduled', label: '定时任务', to: '/tasks/scheduled', icon: ClipboardCheck, adminOnly: true },
  { key: 'runs', label: '执行记录', to: '/tasks/runs', icon: ListChecks },
];

export const profileNavItems: NavDestination[] = [
  { key: 'info', label: '我的信息', icon: UserRound, to: '/profile/info' },
  { key: 'password', label: '更改密码', icon: LockKeyhole, to: '/profile/password' },
  { key: 'notification', label: '消息通知', icon: Bell, to: '/profile/notification' },
];

export const mainNavItems: MainNavItem[] = [
  { key: 'dashboard', label: '市场动态', to: '/dashboard', icon: LayoutDashboard, exact: true },
  {
    key: 'market',
    label: '市场',
    to: '/market/watch-list',
    icon: ChartCandlestick,
    activePathPrefix: '/market/',
    children: marketNavItems,
  },
  { key: 'timeline', label: '时间线', to: '/timeline', icon: CalendarDays },
  {
    key: 'research',
    label: '研究',
    to: '/research/etf-rotation',
    icon: ChartNoAxesCombined,
    activePathPrefix: '/research/',
    children: researchNavItems,
  },
  { key: 'strategies', label: '策略', to: '/strategies', icon: FlaskConical, activePathPrefix: '/strategies', children: strategyNavItems },
  {
    key: 'crypto',
    label: '加密货币',
    to: '/crypto/contracts',
    icon: Bitcoin,
    activePathPrefix: '/crypto/',
    children: cryptoNavItems,
  },
  { key: 'tasks', label: '任务中心', to: '/tasks', icon: ClipboardList, children: taskNavItems },
];

export const allNavDestinations = mainNavItems.flatMap((item) => item.children ?? [item]);
