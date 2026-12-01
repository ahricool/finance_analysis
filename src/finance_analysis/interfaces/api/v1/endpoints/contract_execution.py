"""Shared admin endpoints, bound to the environment by the containing router."""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from finance_analysis.core.time import utc_now
from finance_analysis.crypto_strategy import commands
from finance_analysis.database.models.live_trade import LiveAccountSnapshot
from finance_analysis.database.models.paper_trade import PaperAccountSnapshot
from finance_analysis.interfaces.api.deps import require_admin


class LeverageChange(BaseModel):
    symbol: str = Field(min_length=2, max_length=32)
    leverage: int = Field(strict=True, ge=1, le=10)
    request_id: UUID


def account_settings(env):
    from sqlalchemy import select
    model = LiveAccountSnapshot if env == "live" else PaperAccountSnapshot
    with commands.scope(env) as session:
        view = session.scalar(select(model.payload).order_by(model.id.desc()).limit(1)) or {}
    symbols = set(view.get("tradable_symbols", view.get("demo_symbols", [])))
    settings = dict.fromkeys(symbols)
    settings.update({r["symbol"]: int(r["leverage"]) for r in view.get("symbol_config", [])
                     if r["symbol"] in symbols and r.get("leverage")})
    stamp = view.get("synced_at")
    fresh = bool(stamp and view.get("complete") and 0 <= (utc_now() - datetime.fromisoformat(stamp)).total_seconds() <= 90)
    return settings, fresh


def routes(env):
    router = APIRouter()

    @router.get("/execution")
    def execution():
        settings, fresh = account_settings(env)
        model = commands.model_state(env)
        return {"leverages": settings, "fresh": fresh, "commands": commands.recent(env),
                "target": {k: model[k] for k in ("strategy", "revision", "targets")} if model else None}

    @router.post("/leverage", status_code=202)
    def leverage(change: LeverageChange, user=Depends(require_admin)):
        settings, fresh = account_settings(env)
        if not fresh:
            raise HTTPException(409, "请等待最新完整账户快照")
        if change.symbol not in settings:
            raise HTTPException(422, "该永续合约当前不可交易")
        try:
            return commands.queue_leverage(env, change.symbol, change.leverage, change.request_id, user.id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    return router
