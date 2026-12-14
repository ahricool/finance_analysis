"""Shared private history endpoint mounted under each admin-only account router."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel
from sqlalchemy.orm import Session

from finance_analysis.database.repositories import account_equity
from finance_analysis.interfaces.api.deps import get_db


class EquityPoint(BaseModel):
    time: AwareDatetime
    equity: str | None


class EquityHistory(BaseModel):
    points: list[EquityPoint]
    total: int


def routes(environment: Literal["paper", "live"]) -> APIRouter:
    router = APIRouter()

    @router.get("/equity")
    def equity_history(
        start: AwareDatetime | None = None,
        end: AwareDatetime | None = None,
        db: Session = Depends(get_db),
    ) -> EquityHistory:
        """Return samples in [start, end). Omit both bounds for the entire local history."""
        if start is not None and end is not None and start >= end:
            raise HTTPException(422, "开始时间必须早于结束时间")
        return EquityHistory(**account_equity.history(db, environment, start, end))

    return router
