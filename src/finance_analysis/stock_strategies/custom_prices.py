"""Read-only price recovery for strategy-owned symbols outside the public pool."""

from finance_analysis.integrations.market_data.service import MarketDataService
from finance_analysis.stocks.display import stock_label


def custom_prices(instruments, cached, sessions, market_data=None, *, older_anchors=None):
    """Update cached rows in memory, keeping prices and rebase anchors on one adjustment scale."""
    anchors = older_anchors or {}
    window = set(sessions)
    missing = sorted(
        code for code in instruments
        if window.union(anchors.get(code, ())).difference(row["date"] for row in cached.get(code, ()))
    )
    if not missing:
        return {}, {}

    def failure(code, reason):
        return f"{stock_label(code, instruments[code].get('name'))} 自定义池{reason}，等待重试"

    start = min(window.union(*(anchors.get(c, ()) for c in missing)))
    try:
        service = market_data or MarketDataService(daily_sync=True)
        result = service.get_daily_bars(
            missing, start, sessions[-1], adjustment="forward", source_policy="remote_only",
        )
    except Exception:
        return {}, {code: failure(code, "日线请求失败") for code in missing}

    sources, errors = {}, {}
    for code in missing:
        if code in result.failed_symbols or code in result.request_errors:
            errors[code] = failure(code, "日线请求失败")
            continue
        expected = window.union(anchors.get(code, ()))
        bars = {bar.trade_date: bar for bar in result.data.get(code, ()) if bar.trade_date in expected}
        previous = {row["date"] for row in cached.get(code, ())} & expected
        if not bars.keys() - previous:
            # A successful request can still lack sessions (suspension, IPO). Never invent a bar.
            continue
        if previous - bars.keys():
            errors[code] = failure(code, "前复权窗口不完整")
            continue
        cached[code] = [
            dict(date=d, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume, amount=b.amount)
            for d, b in sorted(bars.items())
        ]
        sources[code] = result.providers_used.get(code, "remote")
    return sources, errors
