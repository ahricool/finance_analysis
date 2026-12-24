"""Read-only forward-adjusted daily market data."""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from finance_analysis.daily_forecast.models import DailyForecast


class DailyBarItem(BaseModel):
    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: int
    amount: float | None = None


class DailyBarsResponse(BaseModel):
    symbol: str
    market: str
    interval: Literal["1d"] = "1d"
    adjustment: Literal["forward"] = "forward"
    source: str | None = None
    history_fallback: bool = False
    items: list[DailyBarItem]
    forecast: DailyForecast | None = None


class ForwardReturnsRequest(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=5000)
    market: Literal["CN", "US"]
    trade_date: date


class ForwardReturnItem(BaseModel):
    code: str
    forward_return_3d: float | None
    forward_return_5d: float | None
    forward_return_20d: float | None = None
    forward_return_10d: float | None


class ForwardReturnsResponse(BaseModel):
    trade_date: date
    items: list[ForwardReturnItem]


class IntradayBarItem(BaseModel):
    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume: int
    turnover: float | None = None
    confirmed: bool
    sampled: bool
    sample_count: int
    partial: bool
    source: str = ""
    trade_session: str | None = None


class IntradayBarsResponse(BaseModel):
    symbol: str
    market: str
    trading_date: date
    generated_at: datetime
    reset: bool
    full_snapshot: bool = False
    history_version: str | None = None
    items: list[IntradayBarItem]
    quote: dict[str, Any]
    events: list[dict[str, Any]]


OpportunityDirection = Literal["bullish", "bearish"]


class OpportunityExit(BaseModel):
    direction: OpportunityDirection
    reason: str
    at: datetime
    stop: float | None = None


class OpportunitySignal(BaseModel):
    kind: str
    direction: OpportunityDirection
    status: Literal["confirmed", "extended"]


class OpportunityTracking(BaseModel):
    as_of: datetime | None
    direction: OpportunityDirection | None
    entry: float | None
    stop: float | None
    opened_at: datetime | None
    event_at: datetime | None
    action: str | None
    exit: OpportunityExit | None
    signals: list[OpportunitySignal]


AlertKind = Literal[
    "box_breakout", "box_retest", "trend_recovery", "trend_continuation", "pivot_breakout", "midday_wave_breakout",
]


class OpportunityAlertPreferencePayload(BaseModel):
    kind: AlertKind
    enabled: bool


class OpportunityAlertPreferences(BaseModel):
    enabled_kinds: list[AlertKind]


class OpportunityTrackingResponse(BaseModel):
    items: dict[str, OpportunityTracking]
