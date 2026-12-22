from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator

Market = Literal["CN", "US", "PERP"]
Value = float | None


class Definition(BaseModel):
    key: str
    version: int
    name: str
    category: str
    description: str
    formula: str
    inputs: list[str]
    params: dict[str, int]
    markets: list[str]
    strategies: list[str] = Field(default_factory=list)
    mode: Literal["cross", "time"]


class Point(BaseModel):
    day: str
    ic: Value
    groups: list[Value]


class Metrics(BaseModel):
    horizon: int
    ic: Value
    rank_ic: Value
    icir: Value
    positive: Value
    periods: int
    eligible: int
    paired: int
    groups: list[Value]
    spread: Value
    net: Value
    turnover: Value
    regimes: dict[str, Value]
    curve: list[Point]


class Balance(BaseModel):
    day: str
    nav: float
    turnover: float
    cost: float
    positions: int


class Ledger(BaseModel):
    total: float
    drawdown: float
    blocked: int
    stale: int
    remaining: int
    ledger: list[Balance]


class Simulation(BaseModel):
    train: Ledger
    test: Ledger
    stress: float
    neighbors: list[float]


class Finding(BaseModel):
    ndx: dict[str, list[Metrics]] | None = None
    key: str
    members: list[str]
    conclusion: str
    train: list[Metrics]
    test: list[Metrics]
    simulation: Simulation | None = None


class Trial(BaseModel):
    keys: list[str]
    selected: bool
    gain: Value
    rank_ic: Value
    correlation: Value
    reason: str


class Comparison(BaseModel):
    matrix: list[list[Value]]
    keys: list[str]
    trials: list[Trial]


class Audit(BaseModel):
    first: str
    last: str
    sessions: int
    observed: int
    symbol_count: int
    row_count: int
    missing: list[str]
    warnings: list[str]
    sources: dict[str, int]


class Result(BaseModel):
    audit: Audit
    items: list[Finding]
    benchmark: dict[str, Ledger]
    correlation: Comparison
    warning: str


class Plan(BaseModel):
    hypothesis: str = ""
    start: str
    split: str
    cost: float
    horizons: list[int] = Field(min_length=1)
    params: dict[str, dict[str, int]]
    keys: list[str]


class Summary(BaseModel):
    id: str = Field(pattern="^[0-9a-f]{32}$")
    created: AwareDatetime
    failure: str | None = None


class Record(Summary):
    market: Market
    catalog: list[Definition]
    environment: dict[str, str]
    plan: Plan
    digest: str | None = None
    result: Result | None = None

    @model_validator(mode="after")
    def validate_status(self):
        if bool(self.failure) == bool(self.result):
            raise ValueError("exactly one of result and failure is required")
        if self.result:
            if not self.digest or set(self.result.benchmark) != {"train", "test"}:
                raise ValueError("missing provenance or benchmark")
            definitions = {f.key for f in self.catalog}
            for item in self.result.items:
                if not set(item.members) <= definitions:
                    raise ValueError("unregistered member")
                for segment in (item.train, item.test):
                    if [m.horizon for m in segment] != self.plan.horizons:
                        raise ValueError("inconsistent horizons")
        return self


class Library(BaseModel):
    catalog: list[Definition]
    history: list[Summary]
    more: bool
    record: Record | None
