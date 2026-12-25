"""Admin-only account data, strategy controls, leverage settings and market close-all."""

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException
from redis.exceptions import RedisError

from finance_analysis.crypto_strategy import commands, risk
from finance_analysis.crypto_strategy.service import switch_history
from finance_analysis.database.repositories import paper_trade as repo
from finance_analysis.interfaces.api.deps import private_no_store, require_admin
from finance_analysis.interfaces.api.v1.endpoints.account_equity import routes as equity_routes
from finance_analysis.interfaces.api.v1.endpoints.contract_execution import CloseAll, close_all, routes as execution_routes
from finance_analysis.interfaces.api.v1.endpoints.trade_alerts import routes as alert_routes
from finance_analysis.interfaces.api.v1.schemas.paper_trade import (
    PaperSnapshot,
    PaperTradeControl,
    StrategyControl,
)
from finance_analysis.integrations.market_data.realtime_state.repository import RealtimeStateRepository
from finance_analysis.market_stream.config import MarketStreamConfig
from finance_analysis.paper_trade.config import DemoConfig
from finance_analysis.paper_trade.runtime import STATUS_KEY, ms, now_ms
from finance_analysis.paper_trade.strategy import D

router = APIRouter(dependencies=[Depends(require_admin), Depends(private_no_store)])
router.include_router(alert_routes("paper"))
router.include_router(equity_routes("paper"))
router.include_router(execution_routes("paper"))


async def connection():
    config = DemoConfig.from_env()
    if config.status != "CONFIGURED":
        return {"status": config.status, "stream_connected": False}
    store = RealtimeStateRepository.from_url(MarketStreamConfig.from_env().redis_url)
    try:
        value = await store.redis.get(STATUS_KEY)
        return json.loads(value) if value else {"status": "WAITING", "stream_connected": False}
    except RedisError:
        return {"status": "UNAVAILABLE", "stream_connected": False}
    finally:
        await store.close()


def data():
    view, equity = repo.snapshots()
    orders, algos, trades, income = [repo.records(k) for k in ("order", "algo", "trade", "income")]
    for record in orders + algos + trades:
        record["source"] = "EXTERNAL"
    commands.label_exchange_records("paper", view, orders + algos, trades)
    net = sum(
        (
            D(r["income"])
            for r in income
            if r.get("incomeType") in {"REALIZED_PNL", "COMMISSION", "FUNDING_FEE"} and r.get("asset") == "USDT"
        ),
        D(0),
    )
    return {
        "trade_control": risk.control_with_risk("paper"),
        "view": view,
        "equity": equity,
        "strategy_switches": switch_history("paper"),
        "orders": list(reversed(orders)),
        "algos": list(reversed(algos)),
        "trades": list(reversed(trades)),
        "income": list(reversed(income)),
        "realized_net": str(net) if view and view.get("complete") else None,
    }


@router.get("", response_model=PaperSnapshot)
async def snapshot():
    result = await asyncio.to_thread(data)
    result["connection"] = await connection()
    return result


def mutation(fn, *args):
    try:
        return fn(*args)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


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
        raise HTTPException(503, "Demo 未连接或核对未完成")
    return view


@router.get("/control", response_model=PaperTradeControl)
def global_control():
    return risk.control_with_risk("paper")


@router.put("/control", response_model=PaperTradeControl)
async def update_global_control(payload: StrategyControl, user=Depends(require_admin)):
    if payload.enabled:
        await require_connection()
    return await asyncio.to_thread(
        mutation, risk.set_trading_control, "paper", payload.enabled, getattr(user, "id", None)
    )


@router.post("/close-all", response_model=PaperTradeControl, status_code=202)
async def close_positions(payload: CloseAll, user=Depends(require_admin)):
    return await close_all("paper", connection, payload, user.id)
