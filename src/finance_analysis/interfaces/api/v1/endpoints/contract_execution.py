"""Shared admin endpoints, bound to the environment by the containing router."""
import asyncio
import logging
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, Field, StrictBool
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from finance_analysis.core.time import utc_now
from finance_analysis.crypto_strategy import commands, leverage as account_leverage, risk
from finance_analysis.crypto_strategy.catalog import FLEX_GROSS_CAP, leverage_parameters
from finance_analysis.crypto_strategy.flexible_leverage import flexible_weight_scale
from finance_analysis.crypto_strategy.period_performance import performance
from finance_analysis.integrations.market_data.realtime_state.repository import RealtimeStateRepository
from finance_analysis.interfaces.api.deps import get_db, require_admin
from finance_analysis.interfaces.api.v1.schemas.strategy_periods import StrategyPeriod
from finance_analysis.market_stream.config import MarketStreamConfig


class ClosePosition(BaseModel):
    symbol: str
    position_side: Literal["LONG", "SHORT", "BOTH"]
    amount: Decimal = Field(allow_inf_nan=False)


class CloseAll(BaseModel, extra="forbid"):
    confirmed: StrictBool
    synced_at: AwareDatetime
    positions: list[ClosePosition] = Field(min_length=1)


async def wake_trader(env):
    # A lost wake-up can only delay the next sync. PostgreSQL owns the actual request.
    store = RealtimeStateRepository.from_url(MarketStreamConfig.from_env().redis_url)
    try:
        await store.redis.set(risk.wake_key(env), str(int(utc_now().timestamp() * 1000)), ex=25)
    finally:
        await store.close()


class LeverageChange(BaseModel):
    symbol: str = Field(min_length=2, max_length=32)
    leverage: int = Field(strict=True, ge=1, le=10)
    request_id: UUID


class LeverageModeChange(BaseModel):
    leverage_mode: Literal["fixed", "flexible"]


class UnifiedLeverageChange(BaseModel):
    leverage: int = Field(strict=True, ge=1, le=10)
    symbols: list[str] = Field(min_length=1)
    request_id: UUID


def account_settings(env):
    with commands.scope(env) as session:
        settings, _, fresh = account_leverage.account_settings(session, env)
        return settings, fresh


async def close_all(env, connection, change: CloseAll, actor_id: int):
    if not change.confirmed:
        raise HTTPException(422, "请先确认全部市价平仓")
    if (await connection())["status"] != "CONNECTED":
        raise HTTPException(503, "账户未连接，请等待重新同步")
    expected = [(p.symbol, p.position_side, p.amount) for p in change.positions]
    try:
        result = await asyncio.to_thread(risk.request_close_all, env, actor_id, change.synced_at, expected)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    try:
        await asyncio.wait_for(wake_trader(env), timeout=1)
    except (RedisError, TimeoutError):
        logging.getLogger(__name__).warning("Trader wake-up unavailable for %s, awaiting regular sync", env)
    return result


def routes(env):
    router = APIRouter()

    def execution_view(view):
        model = commands.model_state(env)
        if not model:
            return {**view, "commands": commands.recent(env), "target": None}
        strategy = model["strategy"]
        gross_cap = FLEX_GROSS_CAP[strategy]
        room = leverage_parameters(strategy)["margin_room"]
        return {**view, "commands": commands.recent(env),
                "target": {**{k: model[k] for k in ("strategy", "revision", "targets")},
                           "weight_scale": str(flexible_weight_scale(model["targets"], min(6, gross_cap), room)),
                           "gross_cap": gross_cap}}

    @router.get("/strategy-periods")
    def strategy_periods(db: Session = Depends(get_db)) -> list[StrategyPeriod]:
        return performance(db, env)

    @router.get("/execution")
    def execution():
        return execution_view(account_leverage.snapshot(env))

    @router.put("/leverage/mode")
    def mode(change: LeverageModeChange, user=Depends(require_admin)):
        try:
            view = account_leverage.set_leverage_mode(env, change.leverage_mode, user.id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return execution_view(view)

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

    @router.post("/leverage/batch", status_code=202)
    def unified_leverage(change: UnifiedLeverageChange, user=Depends(require_admin)):
        try:
            return account_leverage.queue_batch(env, change.leverage, change.symbols, change.request_id, user.id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    return router
