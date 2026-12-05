export const strategy = {
  key: 'ma_dd30', version: '1', name: '均线20/50／1仓／DD30暂停7日／ATR0', markets: ['US'], family: 'ma', slots: 1,
  atr: 0, account_dd: .3, cooldown: 7, risk_engine: '20261021', breadth: false, breakout: false, source_id: 'US_local_f20_s50_long_n1_a0_dd0.3_c7',
  metadata: {
    strategy_key: 'ma_dd30',
    name: '均线20/50／1仓／DD30暂停7日／ATR0',
    research_id: 'US_local_f20_s50_long_n1_a0_dd0.3_c7',
    research_round: '2026-10-21-long-short / 2026-10-22-strategy-ranking',
    research_url: 'https://data.ahri.cool/research/2026-10-21-long-short/',
    category: '均线趋势',
    direction: '纯做多（Long Only）',
    cadence: '每日盘后收盘决策 · 次交易日开盘模拟成交',
    universe: 'us_trend 冻结股票池 + 指数 ETF 池 · 最多 1 仓',
    exposure: '初始 1,000,000 USD · 最多 1 仓（不融资）· 无 ATR · 账户 DD30%/暂停7开盘',
    summary: '美股（US）单仓均线多头排列策略：在长期上升趋势中选取 MA20/MA50 扩张最强的标的持有至跌破 MA20。',
  },
  rules: [
    { key: 'entry', label: '进场条件', text: '收盘>MA20>MA50、收盘>MA200且126日收益>0，按MA20/MA50−1降序。' },
    { key: 'exit', label: '退出条件', text: '每日盘后收盘跌破MA20触发次开盘退出，无固定持有期限。' },
    { key: 'stop_loss', label: '止损条件', text: '账户回撤严格超过30%，下一开盘清仓，暂停7个开盘。' },
    { key: 'take_profit', label: '止盈条件', text: '不设固定目标价止盈；沿MA20多头排列持有至跌破MA20退出。' },
  ],
};
export const day = {
  trade_date: '2026-10-19', nav: 1100000, daily_return: .01, total_return: .1, cagr: .2,
  max_drawdown: -.05, drawdown: -.02, exposure: 1, benchmark_return: .05, created_at: '2026-10-20T02:00:00Z',
  payload: {
    cash: 0, positions: { 'AAPL.US': { name: '苹果', quantity: 5000, entry_price: 200, mark: 220, mark_date: '2026-10-19', peak: 230, stop: null, pending_exit: [] } },
    fills: [{ code: 'AAPL.US', name: '苹果', action: 'BUY', quantity: 5000, price: 200, amount: 1000000, pnl: null, reasons: ['上一交易日候选'], signal_date: '2026-10-16' }],
    adjustments: [], blocked: [], warnings: [], stale_codes: [], sessions: 30, closed_rounds: 2, win_rate: .5, annual_turnover: 3,
    pause_remaining: 0, breadth: null, breadth_denominator: null, provenance: { window_start: '2025-05-01', window_end: '2026-10-19' },
    computed_at: '2026-10-20T02:00:00Z', replayed: false, next_is_historical: false,
    plan: { signal_date: '2026-10-19', execution_date: '2026-10-20', status: 'READY',
      candidates: [{ code: 'AAPL.US', name: '苹果', score: .3, atr: 3, type: 'STOCK', signal_close: 220 }], exits: { 'AAPL.US': [] } },
  },
};
export const lastRun = { trade_date: '2026-10-20', status: 'failed', reason: '测试失败原因：缺少必要市场数据', attempts: 2, updated_at: '2026-10-21T02:00:00Z' };
export const overview = { market: 'US', items: [{ strategy, latest: day, last_run: lastRun, start_date: '2026-09-01', status: 'failed' }] };
export const detail = { market: 'US', strategy, latest: day, last_run: lastRun, start_date: '2026-09-01',
  universe: { stocks: ['AAPL.US'], etfs: ['SPY.US'], breadth: ['AAPL.US'], hash: 'test-frozen-hash' },
  curve: [
    { ...day, trade_date: '2026-10-15', total_return: 0, drawdown: 0, benchmark_return: 0 },
    { ...day, trade_date: '2026-10-16', total_return: .08, drawdown: -.01, benchmark_return: .03 }, day,
  ], days: [day], next_before: null,
};
