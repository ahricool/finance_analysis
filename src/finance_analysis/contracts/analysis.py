"""Evaluate the shared intraday rules on rolling closed minutes."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import chain

from finance_analysis.integrations.market_data.realtime_state.models import CandleState
from finance_analysis.intraday_options.alert_window import contract_minutes
from finance_analysis.intraday_options.analysis_window import FLAT_SOURCE
from finance_analysis.intraday_options.opportunity_tracking import observation
from finance_analysis.intraday_options.opportunities import calculate_opportunities, table_summary
from finance_analysis.intraday_options.structure import calculate_structure
from finance_analysis.intraday_options.scoring import ROLLING_MINUTES, rolling_bars, trend_summary
from finance_analysis.market_stream.indicator_payloads import pattern_payload, trend_payload
from finance_analysis.market_stream.patterns.config import PatternConfig
from finance_analysis.market_stream.patterns.detector import formal_pattern_state
from finance_analysis.market_stream.trend import rolling_ma_trend


def summarize(symbol, rows, now_ms, *, include_alerts=False, alert_prefix=()):
    now = datetime.fromtimestamp(now_ms / 1000, UTC)
    closed = [r for r in rows if r.get("closed") and r["timestamp"] + 60_000 <= now_ms
              and r.get("received_at_ms", r.get("event_time", 0)) <= now_ms]
    if not closed:
        return None
    start_ms = max(r["timestamp"] for r in closed) - (ROLLING_MINUTES - 1) * 60_000
    bars = []
    for row in closed:
        if row["timestamp"] < start_ms:
            continue
        at = datetime.fromtimestamp(row["timestamp"] / 1000, UTC)
        close_time = at + timedelta(minutes=1)
        received = datetime.fromtimestamp(row.get("received_at_ms", row.get("event_time", 0)) / 1000, UTC)
        o, h, l, c, t = (Decimal(str(row[k])) for k in ("open", "high", "low", "close", "turnover"))
        vol = row["volume"]
        is_flat_zero = vol == 0 and o == h == l == c
        bars.append(CandleState(
            symbol=symbol, bar_time=at, confirmed=True, trade_session=None, received_at=max(received, close_time),
            source=FLAT_SOURCE if is_flat_zero else "binance",
            open=o, high=h, low=l, close=c, turnover=t, volume=vol,
        ))
    bars = rolling_bars(symbol, bars, now)
    if not bars:
        return None
    opening = bars[0].bar_time
    trend, windows = trend_summary(bars, opening)
    structure = calculate_structure(bars, opening=opening)
    opportunities = calculate_opportunities(bars, opening=opening)
    start = len(bars)
    while start > 0 and bars[start - 1].is_valid():
        if start < len(bars) and bars[start].bar_time - bars[start - 1].bar_time != timedelta(minutes=1):
            break
        start -= 1
    tail = bars[start:]
    alerts = {}
    if include_alerts:
        alerts["alert_observation"] = observation(
            opportunities, bars, trend, windows, structure=structure,
            minutes=contract_minutes(chain(alert_prefix, closed), now_ms),
        )
    return {
        **alerts,
        "trend_1m": trend_payload(rolling_ma_trend(tail, symbol, bars[-1].bar_time.date())),
        "pattern_1m": pattern_payload(formal_pattern_state(tail, None, bars[-1].bar_time.date(), PatternConfig())) if tail else None,
        "as_of": int(bars[-1].bar_time.timestamp() * 1000) + 60_000,
        "structure": {key: structure[key] for key in ("kind", "phase", "reference")},
        "score": trend["score"], "direction": trend.get("direction"), "state": trend.get("state"),
        "windows": {str(w["minutes"]): {
            "score": w["score"], "direction": w.get("direction"), "returnPct": w.get("return_pct"),
            "dataStatus": w["data_status"], "missingBars": w["missing_bars"], "availableBars": w["available_bars"],
        } for w in windows},
        "reference": any(w["data_status"] != "ready" for w in windows),
        "opportunity": table_summary(opportunities),
    }
