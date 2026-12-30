"""Unrounded values. All session labels are trading dates."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

from finance_analysis.style_ratios.catalog import HISTORY_START, STYLE_NAMES

Market = Literal["CN", "US"]
Rule = Literal["fixed", "reverse", "momentum", "trend", "staged"]
Day = Annotated[date, Field(ge=HISTORY_START)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Edit(Input):
    market: Market
    name: str = Field(min_length=1, max_length=64)
    a: str
    b: str
    rule: Rule
    lower: float | None = Field(default=None, gt=0, lt=100000)
    upper: float | None = Field(default=None, gt=0, lt=100000)
    stop: float | None = None
    confirm: int = Field(5, ge=1, le=60)

    @model_validator(mode="after")
    def check(self):
        if self.a == self.b:
            raise ValueError("分子与分母不能相同")
        if any(x is not None for x in (self.lower, self.upper, self.stop)):
            if not self.lower or not self.upper or self.lower >= self.upper:
                raise ValueError("请填写有效上下限")
            if self.stop is not None and not self.lower < self.stop < self.upper:
                raise ValueError("停投线须在上下限之间")
        return self


class Preferences(Input):
    favorite: bool | None = None
    rule: Rule | None = None
    subscribed: bool | None = None


class Run(Input):
    market: Market
    key: str | None = None
    start: Day | None = None
    end: Day | None = None

    @model_validator(mode="after")
    def check(self):
        if bool(self.start) != bool(self.end) or (self.start and self.start > self.end):
            raise ValueError("日期范围无效")
        return self


class Config(BaseModel):
    market: Market
    name: str
    category: str
    description: str
    rule: Rule
    rules: list[Rule]
    confirm: int
    lower: float | None
    upper: float | None
    stop: float | None
    signals: list[str]


class Leg(BaseModel):
    code: str
    name: str
    source: str
    first: date | None
    last: date | None
    gaps: int

    @computed_field
    @property
    def style_name(self) -> str:
        return STYLE_NAMES.get(self.code) or f"{self.code} - {self.name or '名称暂缺'}"


class Point(BaseModel):
    day: date
    a: float | None
    b: float | None
    raw: float | None
    norm_a: float | None
    norm_b: float | None
    ratio: float | None
    lower: float | None
    upper: float | None
    line: float | None
    reason: str
    side: str | None
    stage: str
    direction: str | None
    remaining: int
    progress: int
    distance: float | None
    distance_pct: float | None
    nav: float | None
    weights: list[float] | None
    rank1: float | None
    rank3: float | None
    rank5: float | None
    p20: float | None
    p50: float | None
    p80: float | None
    change1: float | None
    change5: float | None
    change20: float | None
    change60: float | None
    ma20: float | None
    ma60: float | None
    ma120: float | None
    ma250: float | None


class Card(BaseModel):
    key: str
    config: Config
    private: bool
    favorite: bool
    subscribed: bool
    rule: Rule
    target: date
    actual: date | None
    issue: str | None
    updated: datetime | None
    current: Point | None
    legs: list[Leg]
    spark: list[float | None]
    version: str | None


class Overview(BaseModel):
    target: date
    items: list[Card]


class Outcome(BaseModel):
    horizon: int
    end: date | None
    a: float | None
    b: float | None
    excess: float | None
    status: str


class Event(BaseModel):
    day: date
    planned: date | None
    executed: date | None
    action: str
    ratio: float
    lower: float
    upper: float
    reason: str
    status: str
    outcomes: list[Outcome]


class Group(BaseModel):
    side: str
    horizon: int
    count: int
    win_rate: float | None
    average: float | None
    median: float | None
    worst: float | None


class Stats(BaseModel):
    switches: int
    cycles: int
    open_cycle: bool
    leading_partial: bool
    average_hold: float | None
    buys: int
    weights: list[float] | None


class Events(BaseModel):
    version: str
    events: list[Event]
    groups: list[Group]


class Series(BaseModel):
    version: str
    points: list[Point]
    events: list[Event]


class HoldingPeriod(BaseModel):
    side: Literal["A", "B", "cash", "equal"]
    start: date
    end: date
    days: int
    ongoing: bool
    gap: bool
    total: float | None
    opposite: float | None
    excess: float | None
    drawdown: float | None


class Detail(Card, Events, Series):
    stats: Stats
    periods: list[HoldingPeriod]


class Metric(Stats):
    rule: str
    curve: list[float | None] = []
    parameter: float | None = None
    annual: float | None
    total: float | None
    drawdown: float | None
    peak: date | None
    trough: date | None
    delta: float | None


class Performance(BaseModel):
    version: str
    start: date | None
    days: list[date]
    warmup: int
    fee: float
    rows: list[Metric]
    sensitivity: list[Metric]
    reason: str | None


class Accepted(BaseModel):
    key: str | None = None
    task_id: str


Window = Literal["3m", "1y", "3y", "5y", "all"]
Zone = Literal["leading", "weakening", "lagging", "improving", "boundary"]
Numbers = list[float | None]


class RotationQuery(Input):
    market: Market
    as_of: Day | None = None
    window: Window = "1y"


class RotationMeta(BaseModel):
    market: Market
    target: Day
    visible_from: Day
    offset: int
    window: Window
    benchmark: Leg
    last_valid: Day | None
    rrg_version: str
    risk_version: str
    data_version: str


class RotationAsset(BaseModel):
    leg: Leg
    category: Literal["equity", "gold", "long_treasury", "mid_treasury", "credit"]
    first_point: Day | None
    x: Numbers
    y: Numbers
    zone: list[Zone | None]
    previous: list[Zone | None]
    duration: list[int | None]
    dx: Numbers
    dy: Numbers
    own: Numbers
    excess: Numbers
    reason: list[Literal["asset", "benchmark", "both", "history"] | None]
    last_valid: list[Day | None]


class RotationPair(BaseModel):
    pair_key: str
    name: str
    signals: tuple[str, str]


class RiskComponent(BaseModel):
    pair_key: str
    direction: Literal[-1, 1]
    weight: float
    change20: Numbers
    change60: Numbers
    score: Numbers
    effective: Numbers
    contribution: Numbers
    delta5: Numbers
    weight_delta: Numbers
    reason: list[Literal["gap", "history"] | None]


class RiskSeries(BaseModel):
    score: Numbers
    state: list[Literal["strong_defense", "defense", "neutral", "attack", "strong_attack"] | None]
    coverage: list[float]
    count: list[int]
    reason: list[Literal["coverage", "count"] | None]
    benchmark_index: Numbers
    benchmark20: Numbers
    delta1: Numbers
    delta5: Numbers
    delta20: Numbers
    changed1: list[bool | None]
    changed5: list[bool | None]
    changed20: list[bool | None]


class Rotation(BaseModel):
    meta: RotationMeta
    sessions: list[Day]
    assets: list[RotationAsset]
    pairs: list[RotationPair]
    components: list[RiskComponent]
    risk: RiskSeries
