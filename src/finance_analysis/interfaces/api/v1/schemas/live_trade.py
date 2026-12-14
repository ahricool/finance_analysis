from pydantic import BaseModel, StrictBool

from finance_analysis.interfaces.api.v1.schemas.account_equity import StrategySwitch


class LiveControlUpdate(BaseModel):
    enabled: StrictBool


class LiveControl(BaseModel):
    enabled: bool
    updated_at: str | None
    liquidating: bool = False


class LiveSnapshot(BaseModel):
    environment: str
    control: LiveControl
    connection: dict
    view: dict | None
    equity: list[dict]
    strategy_switches: list[StrategySwitch]
    orders: list[dict]
    algos: list[dict]
    trades: list[dict]
    income: list[dict]
    realized_net: str | None
    control_events: list[dict]
    strategy_count: int
