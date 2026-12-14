"""Strategy transitions shown on the private account equity chart."""

from pydantic import AwareDatetime, BaseModel


class StrategySwitch(BaseModel):
    id: int
    time: AwareDatetime
    equity: str
    from_name: str
    to_name: str
