"""Account-level statistics. Rates are fractions, amounts are in USDT."""

from pydantic import AwareDatetime, BaseModel, FiniteFloat


class StrategyPeriod(BaseModel):
    id: int
    strategy: str
    name: str
    started_at: AwareDatetime
    ended_at: AwareDatetime | None
    as_of: AwareDatetime | None
    start_equity: FiniteFloat
    equity: FiniteFloat | None
    profit: FiniteFloat | None
    return_rate: FiniteFloat | None
    annualized_return: FiniteFloat | None
    max_drawdown: FiniteFloat | None
    duration_seconds: FiniteFloat | None
    holding_seconds: FiniteFloat | None
    trade_count: int | None
    trades_per_day: FiniteFloat | None
