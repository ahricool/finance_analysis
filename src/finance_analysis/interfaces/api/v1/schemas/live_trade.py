from pydantic import BaseModel, StrictBool


class LiveControlUpdate(BaseModel):
    enabled: StrictBool


class LiveControl(BaseModel):
    enabled: bool
    updated_at: str | None
    peak_equity: str | None = None
    peak_observed_at: str | None = None
    drawdown_limit_pct: str = "15"
    triggered_at: str | None = None
    trigger_equity: str | None = None
    trigger_drawdown: str | None = None
    liquidating: bool = False


class LiveSnapshot(BaseModel):
    environment: str
    control: LiveControl
    connection: dict
    view: dict | None
    equity: list[dict]
    orders: list[dict]
    algos: list[dict]
    trades: list[dict]
    income: list[dict]
    realized_net: str | None
    control_events: list[dict]
    strategy_count: int
