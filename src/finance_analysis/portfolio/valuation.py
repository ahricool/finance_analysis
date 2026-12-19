"""Read-only holdings display valuation with quote freshness labels."""

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from finance_analysis.core.time import coerce_aware_utc, utc_isoformat, utc_now
from finance_analysis.database.repositories.stock import InstrumentRepository
from finance_analysis.integrations.market_data import MarketDataService
from finance_analysis.market_stream.config import market_timezone, market_trading_date
from finance_analysis.portfolio.service import PortfolioService
from finance_analysis.portfolio.views import _account_payload, _json_dec, _position_payload


def _price(value) -> Decimal | None:
    if value is None:
        return None
    try:
        price = Decimal(str(value))
    except InvalidOperation:
        return None
    return price if price.is_finite() and price > 0 else None


def position_valuation(item, quote, operations, *, now):
    price = _price(quote.price) if quote is not None else None
    as_of = quote.quote_time if quote is not None else None
    if as_of is None or as_of > now + timedelta(seconds=30):
        price = None
    previous = _price(quote.pre_close) if quote is not None else None
    change = price - previous if price is not None and previous is not None else None
    cost, qty = item["average_cost"], item["quantity"]
    pnl = (price - cost) * qty if price is not None else None
    day_pnl = None
    if change is not None:
        quote_day = market_trading_date(as_of, item["market"])
        # updated_at may be the write time of a backdated trade, not its execution time.
        opened = coerce_aware_utc(item.get("opened_at"))
        if opened is None or market_trading_date(opened, item["market"]) <= quote_day:
            day_pnl = change * qty
            for op in operations:
                when = coerce_aware_utc(op["executed_at"])
                trade_day = market_trading_date(when, item["market"])
                if trade_day > quote_day:
                    day_pnl = None
                    break
                if when <= now and trade_day == quote_day:
                    adjustment = op["quantity"] * (op["price"] - previous)
                    day_pnl += adjustment if op["side"] == "SELL" else -adjustment
    return {
        "current_price": _json_dec(price),
        "market_value": _json_dec(price * qty if price is not None else None),
        "unrealized_pnl": _json_dec(pnl),
        "unrealized_pnl_pct": _json_dec((price / cost - 1) * 100 if price is not None and cost > 0 else None),
        "change_amount": _json_dec(change),
        "change_pct": _json_dec(change / previous * 100 if change is not None else None),
        "day_pnl": _json_dec(day_pnl),
        "quote_time": utc_isoformat(as_of) if as_of is not None else None,
        "quote_source": quote.provider if quote is not None else None,
        "quote_status": (
            "unavailable" if price is None else "delayed" if now - as_of > timedelta(seconds=90) else "current"
        ),
    }


def portfolio_summary(uid: int, market: str, *, service=None, market_data=None, initialize_accounts=True):
    service = service or PortfolioService()
    if initialize_accounts:
        service.ensure_accounts(uid)
    # Fetch quotes outside the DB snapshot. A new position can remain unpriced until the next tick.
    symbols = service.repository.open_symbols(uid=uid, market=market)
    quotes = {}
    if symbols:
        try:
            quotes = (
                market_data.get_realtime_quotes(symbols)
                if market_data is not None
                else MarketDataService().get_cached_quotes(symbols)
            ).data
        except Exception:
            # An unavailable feed must not prevent access to owned positions or cash.
            quotes = {}
    quote_dates = [market_trading_date(q.quote_time, market) for q in quotes.values() if q.quote_time]
    # Include trades after the last quote day to detect positions changed since a stale quote.
    operations_since = (
        datetime.combine(min(quote_dates), time.min, market_timezone(market)).astimezone(UTC)
        if quote_dates else None
    )
    # A slow read can finish after a newer one. Order snapshots by the start of the ledger read.
    snapshot_at = utc_now()
    accounts, positions = service.read_snapshot(uid, market, operations_since=operations_since)
    valuation_at = utc_now()
    symbols = list(dict.fromkeys(item["symbol"] for item in positions))
    names = InstrumentRepository(service.repository.db).names_by_codes(symbols) if symbols else {}
    priced = [
        {
            **_position_payload(item),
            "name": names.get(item["symbol"]),
            **position_valuation(item, quotes.get(item["symbol"]), item.get("operations", []), now=valuation_at),
        }
        for item in positions
    ]
    cash = sum((item["cash"] for item in accounts), Decimal("0"))
    value = sum((Decimal(item["market_value"]) for item in priced if item["market_value"] is not None), Decimal("0"))
    total = cash + value
    for item in priced:
        item["weight"] = (
            _json_dec(Decimal(item["market_value"]) / total) if total > 0 and item["market_value"] is not None else None
        )
    return {
        "market": market,
        "accounts": [_account_payload(item) for item in accounts],
        "cash": _json_dec(cash),
        "market_value": _json_dec(value),
        "total_asset": _json_dec(total),
        "gross_exposure": _json_dec(value / total) if total > 0 else None,
        "positions": priced,
        "missing_quote_count": sum(item["current_price"] is None for item in priced),
        "generated_at": utc_isoformat(snapshot_at),
    }
