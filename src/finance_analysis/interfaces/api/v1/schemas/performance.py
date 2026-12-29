from datetime import datetime
from pydantic import BaseModel, Field


class StrategyFactor(BaseModel):
    key: str
    name: str
    category: str
    market: str
    formula: str


class DateRange(BaseModel):
    start: str
    end: str


class Strategy(BaseModel):
    key: str
    market: str
    name: str
    symbols: list[str]
    research_id: str | None = None
    research_url: str | None = None
    research: dict[str, float] | None = None
    core_factors: list[str] = Field(default_factory=list)
    factors: list[StrategyFactor] = Field(default_factory=list)
    backtest_range: DateRange | None = None


class Trade(BaseModel):
    symbol: str
    name: str | None
    opened: datetime
    closed: datetime
    quantity: float
    entry: float
    exit: float
    gross: float
    pnl: float
    rate: float
    duration: float
    fee: float | None
    funding: float | None
    slippage: float | None
    mfe: float | None
    mae: float | None
    capture: float | None
    leverage: int | None
    capital: float | None = None
    entry_reason: str
    exit_reason: str
    regime: str
    entry_score: float | None = None
    factor_bucket: str = "未知"


class Point(BaseModel):
    time: datetime
    pnl: float
    nav: float | None
    drawdown: float | None


class Quality(BaseModel):
    count: int
    pnl: float
    gross: float
    win_rate: float
    profit_factor: float | None
    payoff: float | None
    expectancy: float
    loss_streak: int
    duration: float
    mfe: float | None
    mae: float | None
    capture: float | None
    mfe_count: int
    mae_count: int
    capture_count: int
    fee: float | None
    funding: float | None
    slippage: float | None


class Group(Quality):
    dimension: str
    label: str
    contribution: float | None


class Series(Quality):
    environment: str
    version: str
    mode: str
    period: int | None
    start: datetime
    end: datetime
    base: float | None
    rate: float | None
    cagr: float | None
    max_drawdown: float | None
    sharpe: float | None
    calmar: float | None
    cost_drag: float | None
    curve: list[Point]
    groups: list[Group]
    trades: list[Trade]


class Report(BaseModel):
    currency: str
    environments: list[str]
    reports: list[Series]
    warnings: list[str]
