"""Serializable realtime quote and candlestick state."""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable, Literal, Mapping, cast


@dataclass(slots=True)
class MarketEvent:
    event_type: str
    symbol: str
    event_time: datetime
    received_at: datetime
    sequence: int | None
    trade_session: str | None
    payload: dict[str, Any]
    connection_generation: int


TrendDirection = Literal["above", "below", "neutral", "insufficient"]


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))


@dataclass(slots=True)
class QuoteState:
    symbol: str
    trading_date: date | None = None
    last_price: Decimal | None = None
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    pre_close: Decimal | None = None
    volume: int | None = None
    turnover: Decimal | None = None
    sequence: int | None = None
    trade_session: str | None = None
    event_time: datetime | None = None
    received_at: datetime | None = None
    source: str = "longbridge"
    timestamp_kind: str = "provider"

    def merge(
        self,
        payload: Mapping[str, Any],
        *,
        event_time: datetime | None,
        received_at: datetime | None,
        trading_date: date | None = None,
    ) -> bool:
        """Merge a partial push without leaking fields across market trading dates."""
        advances_trading_date = False
        if trading_date is not None:
            if self.trading_date is not None and trading_date < self.trading_date:
                return False
            if self.trading_date is None or trading_date > self.trading_date:
                advances_trading_date = True
        if not advances_trading_date and self.event_time and event_time and event_time < self.event_time:
            return False

        incoming_sequence = payload.get("sequence")
        if incoming_sequence is not None:
            incoming_sequence = int(incoming_sequence)
            if not advances_trading_date and self.sequence is not None and incoming_sequence < self.sequence:
                return False

        decimal_fields = {"last_price", "open", "high", "low", "pre_close", "turnover"}
        int_fields = {"volume", "sequence"}
        converted_values: dict[str, Any] = {}
        for field in fields(self):
            name = field.name
            if name not in payload or payload[name] is None:
                continue
            value = payload[name]
            if name in decimal_fields:
                value = _decimal(value)
            elif name in int_fields:
                value = int(value)
            converted_values[name] = value

        if advances_trading_date:
            self._reset_intraday_fields()
            self.trading_date = trading_date
        for name, value in converted_values.items():
            setattr(self, name, value)
        self.event_time = event_time
        self.received_at = received_at
        return True

    def _reset_intraday_fields(self) -> None:
        for name in (
            "last_price",
            "open",
            "high",
            "low",
            "pre_close",
            "volume",
            "turnover",
            "sequence",
            "trade_session",
            "event_time",
            "received_at",
        ):
            setattr(self, name, None)


@dataclass(slots=True)
class CandleState:
    symbol: str
    bar_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    turnover: Decimal | None
    trade_session: str | None
    confirmed: bool
    received_at: datetime
    source: str = "longbridge"
    sampled: bool = False
    sample_count: int = 0
    partial: bool = False

    def __post_init__(self) -> None:
        self.bar_time = self.bar_time.replace(second=0, microsecond=0)

    @property
    def identity(self) -> datetime:
        return self.bar_time

    def indicator_input(self) -> tuple:
        """Content identity for minute updates, independent of transport receipt time."""
        return (self.bar_time, self.open, self.high, self.low, self.close, self.volume, self.turnover,
                self.confirmed, self.partial, self.sampled, self.sample_count, self.source, self.trade_session)

    def is_valid(self) -> bool:
        return (
            all(price is not None and price.is_finite() for price in (self.open, self.high, self.low, self.close))
            and self.open > 0
            and self.high > 0
            and self.low > 0
            and self.close > 0
            and self.high >= max(self.open, self.close, self.low)
            and self.low <= min(self.open, self.close, self.high)
            and self.volume >= 0
        )

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "CandleState":
        bar_time = _datetime(value.get("bar_time") or value.get("timestamp"))
        received_at = _datetime(value.get("received_at")) or bar_time
        if bar_time is None or received_at is None:
            raise ValueError("candlestick requires bar_time and received_at")
        return cls(
            symbol=str(value["symbol"]),
            bar_time=bar_time,
            open=_decimal(value["open"]),  # type: ignore[arg-type]
            high=_decimal(value["high"]),  # type: ignore[arg-type]
            low=_decimal(value["low"]),  # type: ignore[arg-type]
            close=_decimal(value["close"]),  # type: ignore[arg-type]
            volume=int(value.get("volume") or 0),
            turnover=_decimal(value.get("turnover")),
            trade_session=str(value.get("trade_session") or "") or None,
            confirmed=str(value.get("confirmed", "1")).lower() in {"1", "true", "yes"},
            received_at=received_at,
            source=str(value.get("source") or "longbridge"),
            sampled=str(value.get("sampled", "0")).lower() in {"1", "true"},
            sample_count=int(value.get("sample_count") or 0),
            partial=str(value.get("partial", "0")).lower() in {"1", "true"},
        )


def unique_minute_bars(bars: Iterable[CandleState]) -> list[CandleState]:
    """One symbol's chronological minutes, preferring closed bars and then the latest correction."""
    by_minute: dict[datetime, CandleState] = {}
    for bar in bars:
        previous = by_minute.get(bar.bar_time)
        if previous is None or (bar.confirmed, bar.received_at) >= (previous.confirmed, previous.received_at):
            by_minute[bar.bar_time] = bar
    return [by_minute[minute] for minute in sorted(by_minute)]


@dataclass(slots=True)
class TrendState:
    symbol: str
    timeframe: Literal["1m"] = "1m"
    target_period: int = 20
    effective_period: int = 0
    minimum_period: int = 5
    state: TrendDirection = "insufficient"
    streak: int = 0
    ma_value: Decimal | None = None
    close: Decimal | None = None
    distance_pct: Decimal | None = None
    bar_time: datetime | None = None
    trading_date: date | None = None
    trade_session: str | None = None
    confirmed: bool = False
    opportunity: dict | None = None

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "TrendState":
        trading_date = value.get("trading_date")
        state = str(value.get("state") or "insufficient")
        if state not in {"above", "below", "neutral", "insufficient"}:
            state = "insufficient"
        return cls(
            symbol=str(value["symbol"]),
            timeframe="1m",
            opportunity=json.loads(value["opportunity"]) if value.get("opportunity") else None,
            target_period=int(value.get("target_period") or 20),
            effective_period=int(value.get("effective_period") or 0),
            minimum_period=int(value.get("minimum_period") or 5),
            state=cast(TrendDirection, state),
            streak=int(value.get("streak") or 0),
            ma_value=_decimal(value.get("ma_value")),
            close=_decimal(value.get("close")),
            distance_pct=_decimal(value.get("distance_pct")),
            bar_time=_datetime(value.get("bar_time")),
            trading_date=(
                (trading_date if isinstance(trading_date, date) else date.fromisoformat(str(trading_date)))
                if trading_date
                else None
            ),
            trade_session=str(value.get("trade_session") or "") or None,
            confirmed=str(value.get("confirmed", "0")).lower() in {"1", "true", "yes"},
        )
