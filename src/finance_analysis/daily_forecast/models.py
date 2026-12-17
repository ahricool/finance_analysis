"""Daily Kronos forecasts, separate from observed OHLCV."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

PROTOCOL = 1
LOOKBACK = 240
MIN_LOOKBACK = 15
DAILY_HORIZON = 10
BATCH_SIZE = 10


class Prices(BaseModel):
    open: FiniteFloat = Field(gt=0)
    high: FiniteFloat = Field(gt=0)
    low: FiniteFloat = Field(gt=0)
    close: FiniteFloat = Field(gt=0)

    @model_validator(mode="after")
    def validate_range(self):
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            raise ValueError("invalid OHLC range")
        return self


class ObservedBar(Prices):
    timestamp: int
    volume: FiniteFloat = Field(ge=0)
    amount: FiniteFloat | None = Field(default=None, ge=0)


class PredictedBar(Prices):
    timestamp: int


class ForecastWindow(BaseModel):
    symbol: str
    timezone: str
    bars: list[ObservedBar]
    targets: list[int]


class Prediction(BaseModel):
    symbol: str
    bars: list[PredictedBar] = Field(min_length=1, max_length=DAILY_HORIZON)


class Identity(BaseModel):
    protocol: Literal[1]
    device: Literal["mps"]
    interval: Literal["1d"]
    model: Literal["small", "base", "large"]
    weights_revision: str = Field(min_length=1, max_length=128)
    release: str = Field(min_length=1, max_length=64)


class InferenceResult(Identity):
    predictions: list[Prediction] = Field(max_length=BATCH_SIZE)


class ForecastError(BaseModel):
    step: int
    close: float
    error: float
    baseline_error: float


class RecentErrors(BaseModel):
    issued_at: int
    rows: list[ForecastError]


class AverageError(BaseModel):
    step: int
    count: int
    mae: float
    baseline_mae: float


class DailyForecastBar(Prices):
    trade_date: date


class DailyForecastAccuracy(BaseModel):
    trading_date: date
    recent: RecentErrors
    average: list[AverageError]


class DailyForecast(BaseModel):
    symbol: str
    anchor_date: date
    anchor_close: FiniteFloat = Field(gt=0)
    generated_at: datetime
    model: str
    weights_revision: str
    lookback: int
    bars: list[DailyForecastBar] = Field(min_length=1, max_length=DAILY_HORIZON)
    accuracy: DailyForecastAccuracy | None = None
