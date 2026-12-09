/** Public API responses shared by Dashboard component and browser tests. */
export function dashboardResponse(url: URL): object {
  const market = url.searchParams.get('market') ?? 'CN';
  const name = market === 'CN' ? '中际旭创' : 'NVIDIA';
  const code = market === 'CN' ? '300308.SZ' : 'NVDA.US';
  // Mirrors the flat ETF change rows built by endpoints/etf_rotation.py.
  const etfChange = (changeCode: string, changeName: string, action: string, previousAction: string) => ({
    code: changeCode, name: changeName, current_state: 'TRENDING', current_action: action, current_rank: 1,
    previous_state: 'CANDIDATE', previous_action: previousAction, previous_rank: 3, rank_change: 2, composite_score_change: 4.5,
  });
  const change = etfChange(code, name, 'BUY', 'WATCH');
  const path = url.pathname;
  if (/^\/api\/v1\/market-data\/minute-forecast\/[^/]+\/preference$/.test(path)) return { enabled: false };
  if (/^\/api\/v1\/market-data\/opportunity-alert\/[^/]+$/.test(path)) return { enabled: false };
  if (/^\/api\/v1\/crypto\/contracts\/[^/]+\/(?:opportunity-alert|forecast\/preference)$/.test(path)) return { enabled: false };
  if (url.pathname === '/api/v1/market-structure') return {
    market: url.searchParams.get('market') || 'CN', trade_date: '2026-09-08', expected_trade_date: '2026-09-08',
    breadth: { breadth_divergence_5d: 0.028, benchmark_return_5d: 0.035, median_member_return_5d: 0.007,
      member_positive_ratio_5d: 0.6, member_above_ma10_ratio: 0.7, member_above_ma20_ratio: 0.75 },
    rotation: { rotation_velocity_1d: 20, rotation_velocity_3d: 76, rotation_velocity_5d: null },
    leadership: { leadership_concentration_1d: 0.6, leadership_concentration_5d: 0.68, leadership_hhi_5d: 12 },
    metrics: { states: { breadth: 'STRONG_DIVERGENCE', rotation: 'EXTREME' }, universe_key: 'cn_daily_sync',
      member_count: 800, universe_size: 800, data_coverage: 1, benchmark_code: '510300.SH' },
  };
  if (path === '/api/v1/stocks/search') return { items: [], total: 0 };
  if (path === '/api/v1/auth/status') return { loggedIn: true, user: { uid: 1, username: 'Reviewer', role: 'user', extra: {} } };
  if (path === '/api/v1/quant/signals/ranking') return {
    market, trade_date: '2026-09-09', items: [name, market === 'CN' ? '北方华创' : 'Broadcom', market === 'CN' ? '立讯精密' : 'Micron'].map((name, i) => ({ code: `${code}-${i}`, name, final_score: 87.4 - i * 3.2 })),
  };
  if (path === '/api/v1/etf-rotation/ranking') return {
    market, trade_date: '2026-09-09', market_snapshot: { regime: 'RISK_ON' }, items: [],
    changes: { previous_trade_date: '2026-09-08', new_buys: [etfChange('ETF1', market === 'CN' ? '半导体 ETF' : 'Semiconductor ETF', 'BUY', 'HOLD')], new_exits: [etfChange('ETF2', market === 'CN' ? '银行 ETF' : 'Bank ETF', 'EXIT', 'BUY')], rank_movers: [change, change] },
  };
  if (path === '/api/v1/trend-following/dashboard') return {
    market, trade_date: market === 'CN' ? '2026-09-18' : '2026-09-17',
    market_regime: market === 'CN' ? 'RISK_ON' : 'NEUTRAL', market_score: market === 'CN' ? 72.4 : 53.2,
    score_breakdown: market === 'CN' ? { trend: 76, breadth: 71, risk: 68 } : { trend: 56, breadth: 51, risk: 48 },
    features: { lifecycle_counts: { IGNITION: 12, EMERGING: 35, EXPANSION: 64, MATURE: 81, EXHAUSTION: 17, BROKEN: 40 }, high_fragility_count: 23 },
    changes: { previous_trade_date: '2026-09-08', state_counts: { CANDIDATE: 0, TRENDING: 12, WEAKENING: 4, BROKEN: 0 }, highlights: [
      { code, name, previous_state: 'CANDIDATE', current_state: 'TRENDING' },
      { code: 'weak', name: market === 'CN' ? '贵州茅台' : 'Apple', previous_state: 'TRENDING', current_state: 'WEAKENING' },
    ] },
  };
  if (path === '/api/v1/timeline') {
    const base = { market: 'US', related_symbols: [], importance: 'high', impact: null, importance_score: null, detail_payload: {} };
    const items = [
      { ...base, id: 'finance_event:1', event_time: '2026-09-12T20:00:00Z', category: 'event', calendar_type: 'earnings', title: 'ORCL FY27 Q1 财报', summary: '', detail_payload: { currency: 'USD', eps_estimate: 1.36, market_session: 'amc' } },
      { ...base, id: 'finance_event:2', event_time: '2026-09-10T12:30:00Z', category: 'event', calendar_type: 'macro', title: '美国消费者价格指数 CPI', summary: '关注核心通胀与利率预期', importance: 'critical' },
      { ...base, id: 'news:1', event_time: '2026-09-09T07:50:00Z', category: 'news', title: 'NVIDIA 上调 AI Server 需求预期', summary: '数据中心订单增长，关注资本开支与产能交付', related_symbols: ['NVDA', 'AMD'], importance_score: 9, impact: 'bullish' },
      { ...base, id: 'report:1', event_time: '2026-09-09T07:30:00Z', category: 'analysis', title: '科技板块继续强于大盘', summary: '市场方向仍待成交确认，复核关键价位与开盘量能' },
      { ...base, id: 'news:2', event_time: '2026-09-09T06:30:00Z', category: 'news', title: '美债收益率回落，成长股估值迎来修复', summary: '关注后续经济数据对风险偏好的影响', related_symbols: ['TLT'], impact: 'bullish' },
      { ...base, id: 'report:2', event_time: '2026-09-09T05:00:00Z', category: 'analysis', market: 'CN', title: 'A股午后观察：成交集中于科技主线', summary: '板块持续性仍需确认，避免短期追高' },
      { ...base, id: 'news:3', event_time: '2026-09-08T20:00:00Z', category: 'news', title: '半导体供应链展望上调', summary: '新增订单反映需求韧性，关注存储价格变化' },
      { ...base, id: 'news:4', event_time: '2026-09-08T18:00:00Z', category: 'news', title: '能源板块承压，原油需求预期走弱', summary: '周期板块相对表现回落', impact: 'bearish' },
    ];
    return { items: url.searchParams.get('category') === 'event' ? items.filter(item => item.category === 'event') : items, total: items.length, next_cursor: null, has_more: false, limit: 10 };
  }
  if (path === '/api/v1/market-data/opportunity-tracking') return { items: {} };
  if (path === '/api/v1/crypto/paper-trade/trade-alerts' || path === '/api/v1/crypto/live-trade/trade-alerts') {
    return { enabled: false, editable: true };
  }
  if (path === '/api/v1/crypto/contracts/favorites') return [];
  if (/^\/api\/v1\/crypto\/contracts\/[^/]+\/forecast(?:\/preference)?$/.test(path)) return { enabled: false };
  throw new Error(`Unexpected Dashboard request: ${path}`);
}
