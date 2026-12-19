from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from finance_analysis.crypto_strategy import simulation
from finance_analysis.crypto_strategy.catalog import ACTIVE_CATALOG, config, strategy_metadata, strategy_rules
from finance_analysis.crypto_strategy.service import overview, switch
from finance_analysis.interfaces.api.v1.endpoints.trade_alerts import routes as alert_routes, contract_scope
from finance_analysis.interfaces.api.deps import private_no_store, require_admin

router = APIRouter(dependencies=[Depends(require_admin), Depends(private_no_store)])


class Selection(BaseModel):
    strategy: str


@router.get("")
def catalog():
    return overview()


@router.get("/backtests")
def backtests():
    return {
        "items": [
            {
                "key": key,
                "name": preset["name"],
                "description": preset["description"],
                "declared_symbols": preset["declared_symbols"],
                "research": preset["research"],
                "backtest": preset["backtest"],
                "parameters": config(key),
                "metadata": strategy_metadata(key),
                "rules": strategy_rules(key),
            }
            for key, preset in ACTIVE_CATALOG.items()
        ]
    }


@router.put("/{environment}", status_code=204)
def select_strategy(environment: Literal["paper", "live"], payload: Selection, user=Depends(require_admin)):
    try:
        switch(environment, payload.strategy, user.id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


simulation_router = APIRouter(dependencies=[Depends(private_no_store)])
simulation_router.include_router(alert_routes(contract_scope), prefix="/{strategy_key}")


@simulation_router.get("")
def simulations():
    return simulation.overview()
