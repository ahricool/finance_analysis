from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class StrategyControl(BaseModel):
    enabled: bool


class ManualOrder(BaseModel):
    request_id: UUID
    symbol: str = Field(pattern=r"^[A-Z0-9]{2,32}$")
    side: Literal["BUY", "SELL"]
    order_type: Literal["MARKET", "LIMIT", "STOP_MARKET", "TAKE_PROFIT_MARKET"]
    quantity: Decimal = Field(gt=0, max_digits=28, decimal_places=12)
    price: Decimal | None = Field(default=None, gt=0, max_digits=28, decimal_places=12)
    trigger_price: Decimal | None = Field(default=None, gt=0, max_digits=28, decimal_places=12)
    reduce_only: bool = False
    confirm_demo: Literal[True]

    @model_validator(mode="after")
    def validate_price(self):
        if (self.order_type == "LIMIT") != (self.price is not None):
            raise ValueError("Limit order requires price")
        if (self.order_type in {"STOP_MARKET", "TAKE_PROFIT_MARKET"}) != (self.trigger_price is not None):
            raise ValueError("Conditional order requires trigger price")
        return self


class OrderAction(BaseModel):
    request_id: UUID
    symbol: str = Field(pattern=r"^[A-Z0-9]{2,32}$")
    exchange_id: str | None = Field(default=None, pattern=r"^[0-9]{1,32}$")
    algo: bool = False
    position_side: Literal["BOTH", "LONG", "SHORT"] = "BOTH"
    confirm_demo: Literal[True]


class ClosePosition(BaseModel):
    request_id: UUID
    symbol: str = Field(pattern=r"^[A-Z0-9]{2,32}$")
    position_side: Literal["BOTH", "LONG", "SHORT"] = "BOTH"
    confirm_demo: Literal[True]
    expected_quantity: Decimal = Field(max_digits=28, decimal_places=12)
    expected_entry_price: Decimal | None = Field(default=None, gt=0, max_digits=28, decimal_places=12)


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
    strategies: list[dict]
    intents: list[dict]
    orders: list[dict]
    algos: list[dict]
    trades: list[dict]
    income: list[dict]
    realized_net: str | None
