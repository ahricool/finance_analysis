"""Convert Longbridge SDK push objects into provider-independent events."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from finance_analysis.integrations.market_data.realtime_state.models import (
    CandleState,
    MarketEvent,
)  # pragma: allowlist secret

CN_VOLUME_MULTIPLIER = 100


def longbridge_market_from_symbol(symbol: str) -> str | None:
    """Return the canonical market represented by a Longbridge symbol."""
    normalized = str(symbol or "").strip().upper()
    if normalized.endswith((".SH", ".SZ")):
        return "CN"
    if normalized.endswith(".HK"):
        return "HK"
    if normalized.endswith(".US"):
        return "US"
    return None


def normalize_longbridge_volume(
    value: Any,
    *,
    market: str | None = None,
) -> int | None:
    """Convert Longbridge volume to the application's share-based unit.

    Longbridge reports Shanghai and Shenzhen volume in board lots, while the
    unified market-data models store volume in shares. The provider's CN volume
    unit has a fixed 100-share conversion for this integration.
    """
    if value is None:
        return None
    volume = int(value)
    if str(market or "").strip().upper() != "CN":
        return volume
    return volume * CN_VOLUME_MULTIPLIER


def longbridge_datetime_to_utc(value: Any, fallback: datetime) -> datetime:
    if value is None:
        return fallback

    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc)

        # Longbridge SDK's naive datetime represents the system local time.
        return datetime.fromtimestamp(value.timestamp(), tz=timezone.utc)

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return fallback
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                return datetime.fromtimestamp(float(text), tz=timezone.utc)
            except (TypeError, ValueError, OSError):
                return fallback
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc)
        return datetime.fromtimestamp(parsed.timestamp(), tz=timezone.utc)

    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return fallback


def try_parse_longbridge_datetime(value: Any) -> datetime | None:
    """Parse a Longbridge timestamp without substituting now()."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    sentinel = datetime(1, 1, 1, tzinfo=timezone.utc)
    parsed = longbridge_datetime_to_utc(value, sentinel)
    if parsed == sentinel:
        return None
    return parsed


def _time(value: Any, fallback: datetime) -> datetime:
    return longbridge_datetime_to_utc(value, fallback)


def _session(value: Any) -> str | None:
    if value is None:
        return None
    text = getattr(value, "name", None) or str(value)
    return text or None


def normalize_quote(symbol: str, push: Any, *, generation: int) -> MarketEvent:
    received_at = datetime.now(timezone.utc)
    event_time = _time(getattr(push, "timestamp", None), received_at)
    payload: dict[str, Any] = {
        "timestamp_kind": "provider" if try_parse_longbridge_datetime(getattr(push, "timestamp", None)) else "received"
    }
    for source, target in (
        ("last_done", "last_price"),
        ("prev_close", "pre_close"),
        ("open", "open"),
        ("high", "high"),
        ("low", "low"),
        ("volume", "volume"),
        ("turnover", "turnover"),
        ("sequence", "sequence"),
    ):
        value = getattr(push, source, None)
        if value is not None:
            if source == "volume":
                value = normalize_longbridge_volume(
                    value,
                    market=longbridge_market_from_symbol(symbol),
                )
            payload[target] = value
    trade_session = _session(getattr(push, "trade_session", None))
    payload["trade_session"] = trade_session
    return MarketEvent(
        event_type="quote",
        symbol=symbol,
        event_time=event_time,
        received_at=received_at,
        sequence=payload.get("sequence"),
        trade_session=trade_session,
        payload=payload,
        connection_generation=generation,
    )


def normalize_quote_reference(symbol: str, quote: Any, *, generation: int) -> MarketEvent:
    """Normalize fields that are available from snapshots but absent from quote pushes."""
    received_at = datetime.now(timezone.utc)
    event_time = _time(getattr(quote, "timestamp", None), received_at)
    prev_close = getattr(quote, "prev_close", None)
    payload = {"pre_close": prev_close} if prev_close is not None else {}
    return MarketEvent(
        event_type="quote_reference",
        symbol=symbol,
        event_time=event_time,
        received_at=received_at,
        sequence=None,
        trade_session=None,
        payload=payload,
        connection_generation=generation,
    )


def normalize_quote_snapshot(symbol: str, quote: Any, *, generation: int) -> MarketEvent:
    """Normalize a full pre-subscription snapshot without treating it as a live push."""
    event = normalize_quote(symbol, quote, generation=generation)
    event.event_type = "quote_snapshot"
    if longbridge_market_from_symbol(symbol) != "US":
        return event
    from finance_analysis.market_stream.config import market_trading_date

    regular_time = try_parse_longbridge_datetime(getattr(quote, "timestamp", None))
    event.trade_session = "Intraday"
    event.payload["trade_session"] = "Intraday"
    candidates = []
    for attr, session in (("pre_market_quote", "Pre"), ("post_market_quote", "Post"), ("overnight_quote", "Overnight")):
        raw = getattr(quote, attr, None)
        stamp = try_parse_longbridge_datetime(getattr(raw, "timestamp", None))
        try:
            price = Decimal(str(getattr(raw, "last_done", None)))
        except (InvalidOperation, TypeError, ValueError):
            continue
        if stamp is not None and price.is_finite() and price > 0 and (
            regular_time is None or stamp > regular_time
        ) and stamp <= event.received_at:
            candidates.append((stamp, session, raw))
    if not candidates:
        return event
    stamp, session, raw = max(candidates, key=lambda item: item[0])
    extended = normalize_quote(symbol, raw, generation=generation)
    extended.event_type = "quote_snapshot"
    extended.trade_session = session
    extended.payload["trade_session"] = session
    # Compare consistently against the prior regular close rather than a previous extended session.
    extended.payload.pop("pre_close", None)
    if regular_time is not None:
        same_day = market_trading_date(regular_time, "US") == market_trading_date(stamp, "US")
        reference = getattr(quote, "prev_close" if same_day else "last_done", None)
        if reference is not None:
            extended.payload["pre_close"] = reference
    return extended


def normalize_candlestick(symbol: str, push: Any, *, generation: int) -> MarketEvent | None:
    received_at = datetime.now(timezone.utc)
    candle = getattr(push, "candlestick", push)
    # Receipt time cannot identify which minute a closed candle belongs to.
    try:
        event_time = try_parse_longbridge_datetime(getattr(candle, "timestamp", None))
    except (OverflowError, OSError, ValueError):
        return None
    if event_time is None:
        return None
    trade_session = _session(getattr(candle, "trade_session", None))
    payload = {
        "bar_time": event_time,
        "open": getattr(candle, "open", None),
        "high": getattr(candle, "high", None),
        "low": getattr(candle, "low", None),
        "close": getattr(candle, "close", None),
        "volume": normalize_longbridge_volume(
            getattr(candle, "volume", 0),
            market=longbridge_market_from_symbol(symbol),
        ),
        "turnover": getattr(candle, "turnover", None),
        "trade_session": trade_session,
        "confirmed": bool(getattr(push, "is_confirmed", False)),
    }
    return MarketEvent(
        event_type="candle_1m",
        symbol=symbol,
        event_time=event_time,
        received_at=received_at,
        sequence=None,
        trade_session=trade_session,
        payload=payload,
        connection_generation=generation,
    )


def event_to_candle(event: MarketEvent) -> CandleState:
    payload = event.payload
    return CandleState(
        symbol=event.symbol,
        bar_time=payload["bar_time"],
        open=Decimal(str(payload["open"])),
        high=Decimal(str(payload["high"])),
        low=Decimal(str(payload["low"])),
        close=Decimal(str(payload["close"])),
        volume=int(payload.get("volume") or 0),
        turnover=Decimal(str(payload["turnover"])) if payload.get("turnover") is not None else None,
        trade_session=payload.get("trade_session"),
        confirmed=bool(payload.get("confirmed")),
        received_at=event.received_at,
    )
