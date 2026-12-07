from pydantic import BaseModel, StrictBool


class StrategyControl(BaseModel):
    enabled: StrictBool


class PaperConnection(BaseModel):
    status: str
    stream_connected: bool
    reason: str | None = None


class PaperTradeControl(BaseModel):
    enabled: bool
    updated_at: str | None
    peak_equity: str | None = None
    peak_observed_at: str | None = None
    drawdown_limit_pct: str = "15"
    triggered_at: str | None = None
    trigger_equity: str | None = None
    trigger_drawdown: str | None = None
    liquidating: bool = False


class PaperSnapshot(BaseModel):
    trade_control: PaperTradeControl
    connection: PaperConnection
    view: dict | None
    equity: list[dict]
    orders: list[dict]
    algos: list[dict]
    trades: list[dict]
    income: list[dict]
    realized_net: str | None
