"""Read and update the shared notification switch independently of execution controls."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from finance_analysis.database.models.notification import TradeAlertPreference
from finance_analysis.interfaces.api.deps import get_db, private_no_store, require_admin, require_current_user


class TradeAlerts(BaseModel):
    enabled: bool


class TradeAlertState(TradeAlerts):
    editable: bool


def stock_scope(strategy_key: str, market: str):
    from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES, definition
    if not definition(strategy_key, market, ACTIVE_STRATEGIES):
        raise HTTPException(404, "未知市场或策略")
    return f"stock:{market}:{strategy_key}"


def contract_scope(strategy_key: str):
    from finance_analysis.crypto_strategy.catalog import ACTIVE_CATALOG
    if strategy_key not in ACTIVE_CATALOG:
        raise HTTPException(404, "未知合约策略")
    return f"contract:{strategy_key}"


def routes(scope, *, path="/trade-alerts"):
    resolve = scope if callable(scope) else lambda: scope
    router = APIRouter(dependencies=[Depends(private_no_store)])

    @router.get(path)
    def read(db: Session = Depends(get_db), user=Depends(require_current_user), target=Depends(resolve)) -> TradeAlertState:
        return TradeAlertState(enabled=db.get(TradeAlertPreference, target) is not None, editable=user.role == "admin")

    @router.put(path)
    def update(payload: TradeAlerts, user=Depends(require_admin), db: Session = Depends(get_db),
               target=Depends(resolve)) -> TradeAlerts:
        if payload.enabled:
            db.execute(insert(TradeAlertPreference).values(scope=target, uid=user.id).on_conflict_do_nothing())
        else:
            db.execute(delete(TradeAlertPreference).where(TradeAlertPreference.scope == target))
        db.commit()
        return payload

    return router
