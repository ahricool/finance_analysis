"""Shared simulations and research are authenticated. Account history is admin-only."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime

from finance_analysis.interfaces.api.deps import get_db, private_no_store, require_current_user
from finance_analysis.interfaces.api.v1.schemas.performance import Report, Strategy
from finance_analysis.performance import service

router = APIRouter(dependencies=[Depends(private_no_store), Depends(require_current_user)])


@router.get("/strategies", response_model=list[Strategy])
def strategies():
    return service.catalog()


@router.get("", response_model=Report)
def analyze(
    market: Literal["contract", "CN", "US", "options"],
    key: str,
    start: AwareDatetime,
    end: AwareDatetime,
    environment: Literal["all", "simulation", "paper", "live", "backtest"] = "all",
    symbol: str = Query("", max_length=64),
    db=Depends(get_db),
    user=Depends(require_current_user),
):
    admin = user.role == "admin"
    if environment in ("paper", "live") and not admin:
        raise HTTPException(403, "仅管理员可查看交易账户")
    try:
        return service.report(
            db, market=market, key=key, start=start, end=end, symbol=symbol, environment=environment, admin=admin
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
