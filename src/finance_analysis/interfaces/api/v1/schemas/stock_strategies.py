"""Explicit stock simulation HTTP contract; financial values are ratios and local currency."""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Market = Literal["CN", "US"]


class Rule(BaseModel):
    key: str | None = None
    label: str
    text: str


class StrategyMetadata(BaseModel):
    strategy_key: str
    name: str
    research_id: str
    research_round: str
    research_url: str | None = None
    category: str
    direction: str
    cadence: str
    universe: str
    exposure: str
    summary: str


class Strategy(BaseModel):
    raw_db: bool = False
    observation_start: date | None = None
    key: str
    version: str
    name: str
    markets: tuple[Market, ...]
    family: str
    slots: int
    atr: float
    account_dd: float
    cooldown: int
    risk_engine: str
    breadth: bool
    breakout: bool
    source_id: str
    metadata: StrategyMetadata | None = None
    rules: list[Rule]


Leg = Literal["stock", "force", "park"]


class Candidate(BaseModel):
    target: float | None = None
    leg: Leg | None = None
    score_label: str | None = None
    code: str
    name: str
    score: float
    atr: float
    type: str
    signal_close: float


class MarketGate(BaseModel):
    target: float | None = None
    score: float
    regime: str
    weak_days: int
    stock_on: bool
    force_on: bool
    park_on: bool
    cash_only: bool
    stock_candidates_total: int | None = None
    fund_candidates_total: int | None = None


class Plan(BaseModel):
    market: MarketGate | None = None
    signal_date: date
    execution_date: date
    status: Literal["PAUSED", "READY"]
    candidates: list[Candidate]
    exits: dict[str, list[str]]


class Position(BaseModel):
    leg: Leg | None = None
    opened_date: date | None = None
    name: str
    quantity: float
    entry_price: float
    mark: float
    mark_date: date
    peak: float
    stop: float | None
    pending_exit: list[str]


class Fill(BaseModel):
    fee: float | None = None
    entry_score: float | None = None
    factor_bucket: str | None = None
    leg: Leg | None = None
    opened_date: date | None = None
    code: str
    name: str
    action: Literal["BUY", "SELL"]
    quantity: float
    price: float
    amount: float
    pnl: float | None
    reasons: list[str]
    signal_date: date


class Ledger(BaseModel):
    cash: float
    positions: dict[str, Position]
    fills: list[Fill]
    adjustments: list[dict[str, Any]]
    blocked: list[dict[str, Any]]
    plan: Plan
    warnings: list[str]
    stale_codes: list[str]
    sessions: int
    closed_rounds: int
    win_rate: float | None
    annual_turnover: float
    pause_remaining: int
    breadth: float | None
    breadth_denominator: int | None
    provenance: dict[str, Any]
    computed_at: datetime
    replayed: bool
    next_is_historical: bool


class Metrics(BaseModel):
    trade_date: date
    nav: float
    daily_return: float
    total_return: float
    cagr: float | None
    max_drawdown: float
    drawdown: float
    exposure: float
    benchmark_return: float | None


class Day(Metrics):
    payload: Ledger
    created_at: datetime


class Run(BaseModel):
    trade_date: date
    status: Literal["success", "waiting", "failed"]
    reason: str | None
    attempts: int
    updated_at: datetime


class RecentFill(Fill):
    trade_date: date


class Item(BaseModel):
    recent_fills: list[RecentFill] = Field(default_factory=list)
    strategy: Strategy
    latest: Day | None
    last_run: Run | None
    start_date: date | None
    status: Literal["success", "waiting", "failed", "not_started", "catching_up"]


class Overview(BaseModel):
    expected_date: date
    market: Market
    items: list[Item]


class Detail(BaseModel):
    recent_fills: list[RecentFill] = Field(default_factory=list)
    expected_date: date
    market: Market
    strategy: Strategy
    latest: Day | None
    last_run: Run | None
    start_date: date | None
    universe: dict[str, Any] | None
    curve: list[Metrics]
    days: list[Day]
    next_before: date | None


class RunRequest(BaseModel):
    market: Market | None = None
    strategy_key: str | None = Field(None, min_length=1, max_length=64)


class RunResponse(BaseModel):
    task_id: str
    status: Literal["pending"] = "pending"
