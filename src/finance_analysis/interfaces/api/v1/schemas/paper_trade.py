from pydantic import BaseModel, StrictBool

from finance_analysis.interfaces.api.v1.schemas.account_equity import StrategySwitch


class StrategyControl(BaseModel):
    enabled: StrictBool


class PaperConnection(BaseModel):
    status: str
    stream_connected: bool
    reason: str | None = None


class PaperTradeControl(BaseModel):
    enabled: bool
    updated_at: str | None
    liquidating: bool = False


class PaperSnapshot(BaseModel):
    trade_control: PaperTradeControl
    connection: PaperConnection
    view: dict | None
    equity: list[dict]
    strategy_switches: list[StrategySwitch]
    orders: list[dict]
    algos: list[dict]
    trades: list[dict]
    income: list[dict]
    realized_net: str | None
