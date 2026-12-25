"""Admin-only account data, strategy controls, leverage settings and market close-all."""

import asyncio
import json
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from redis.exceptions import RedisError

from finance_analysis.database.repositories import live_trade as repo
from finance_analysis.crypto_strategy import commands, risk
from finance_analysis.crypto_strategy.service import switch_history
from finance_analysis.interfaces.api.v1.endpoints.account_equity import routes as equity_routes
from finance_analysis.interfaces.api.v1.endpoints.contract_execution import CloseAll, close_all, routes as execution_routes
from finance_analysis.interfaces.api.deps import require_admin, private_no_store
from finance_analysis.interfaces.api.v1.schemas.live_trade import LiveControl, LiveControlUpdate, LiveSnapshot
from finance_analysis.integrations.market_data.realtime_state.repository import RealtimeStateRepository
from finance_analysis.market_stream.config import MarketStreamConfig
from finance_analysis.crypto_strategy.catalog import ACTIVE_CATALOG
from finance_analysis.live_trade.config import LiveConfig
from finance_analysis.live_trade.runtime import STATUS_KEY, ms, now_ms

from finance_analysis.interfaces.api.v1.endpoints.trade_alerts import routes as alert_routes

router = APIRouter(dependencies=[Depends(require_admin), Depends(private_no_store)])
router.include_router(alert_routes("live"))
router.include_router(equity_routes("live"))
router.include_router(execution_routes("live"))


async def connection():
    if not LiveConfig.from_env().configured:
        return {"status": "NOT_CONFIGURED", "stream_connected": False}
    store = RealtimeStateRepository.from_url(MarketStreamConfig.from_env().redis_url)
    try:
        value = await store.redis.get(STATUS_KEY)
        result = json.loads(value) if value else {"status": "WAITING", "stream_connected": False}
        return result
    except RedisError:
        return {"status": "UNAVAILABLE", "stream_connected": False}
    finally:
        await store.close()


def data():
    view, equity = repo.snapshots()
    orders, algos, trades, income = [repo.records(kind) for kind in ("order", "algo", "trade", "income")]
    for record in orders + algos + trades:
        record["source"] = "EXTERNAL"
    commands.label_exchange_records("live", view, orders + algos, trades)
    net = sum(
        (
            Decimal(r["income"])
            for r in income
            if r.get("asset") == "USDT" and r.get("incomeType") in {"REALIZED_PNL", "COMMISSION", "FUNDING_FEE"}
        ),
        Decimal(0),
    )
    return {
        "environment": "LIVE",
        "control": risk.control_with_risk("live"),
        "view": view,
        "equity": equity,
        "strategy_switches": switch_history("live"),
        "orders": orders,
        "algos": algos,
        "trades": trades,
        "income": income,
        "realized_net": str(net) if view and view.get("complete") else None,
        "control_events": repo.events(),
        "strategy_count": len(ACTIVE_CATALOG),
    }


@router.get("", response_model=LiveSnapshot)
async def snapshot():
    result = await asyncio.to_thread(data)
    result["connection"] = await connection()
    return result


async def require_connection():
    view, _ = await asyncio.to_thread(repo.snapshots)
    synced_at = view.get("synced_at") if isinstance(view, dict) else None
    if (
        (await connection())["status"] != "CONNECTED"
        or not view
        or not view.get("complete")
        or not synced_at
        or now_ms() - ms(synced_at) > 90_000
    ):
        raise HTTPException(503, "Live 账户未连接或核对未完成")
    return view


def _mutation(fn, *args):
    try:
        return fn(*args)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/control", response_model=LiveControl)
def control():
    return risk.control_with_risk("live")


@router.put("/control", response_model=LiveControl)
async def update_control(payload: LiveControlUpdate, user=Depends(require_admin)):
    if payload.enabled:
        await require_connection()
    return await asyncio.to_thread(_mutation, risk.set_trading_control, "live", payload.enabled, user.id)


@router.post("/close-all", response_model=LiveControl, status_code=202)
async def close_positions(payload: CloseAll, user=Depends(require_admin)):
    return await close_all("live", connection, payload, user.id)
