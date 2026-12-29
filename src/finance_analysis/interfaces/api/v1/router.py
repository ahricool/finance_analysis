# -*- coding: utf-8 -*-
"""
===================================
API v1 路由聚合
===================================

职责：
1. 聚合 v1 版本的所有 endpoint 路由
2. 统一添加 /api/v1 前缀
"""

from fastapi import APIRouter

from finance_analysis.interfaces.api.v1.endpoints import (  # pragma: allowlist secret
    notifications,
    crypto,
    auth,
    timeline,
    celery_demo,
    etf_rotation,
    market_data,
    macro,
    quant,
    stocks,
    tasks,
    trend_following,
    usage,
    watch_list,
)

# 创建 v1 版本主路由
router = APIRouter(prefix="/api/v1")

router.include_router(auth.router, prefix="/auth", tags=["Auth"])

router.include_router(stocks.router, prefix="/stocks", tags=["Stocks"])

router.include_router(
    market_data.router,
    prefix="/market-data",
    tags=["MarketData"],
)

router.include_router(usage.router, prefix="/usage", tags=["Usage"])

router.include_router(
    watch_list.router,
    prefix="/watch-list",
    tags=["WatchList"],
)

router.include_router(
    timeline.router,
    prefix="/timeline",
    tags=["Timeline"],
)

router.include_router(
    celery_demo.router,
    prefix="/celery",
    tags=["Celery"],
)

router.include_router(
    tasks.router,
    prefix="/tasks",
    tags=["Tasks"],
)

router.include_router(quant.router, prefix="/quant", tags=["Quant"])

router.include_router(etf_rotation.router, prefix="/etf-rotation", tags=["ETF Rotation"])

router.include_router(trend_following.router, prefix="/trend-following", tags=["Trend Following"])

router.include_router(crypto.router, prefix="/crypto", tags=["Crypto"])

router.include_router(notifications.router, prefix="/notifications", tags=["Notifications"])

from .endpoints import market_structure
router.include_router(market_structure.router, prefix="/market-structure", tags=["Market Structure"])

router.include_router(macro.router, prefix="/macro", tags=["US Macro"])

from .endpoints import industry_strength
router.include_router(industry_strength.router, prefix="/industry-strength", tags=["Industry Strength"])

from .endpoints import holdings
router.include_router(holdings.router, prefix="/holdings", tags=["Holdings"])


from .endpoints import market_sentiment
router.include_router(market_sentiment.router, prefix="/market-sentiment", tags=["Market Sentiment"])

from .endpoints import dragon_tiger_flow
router.include_router(dragon_tiger_flow.router, prefix="/dragon-tiger-flow", tags=["Dragon Tiger Flow"])
from .endpoints import confluence
router.include_router(confluence.router, prefix="/confluence", tags=["Confluence"])

from .endpoints import intraday_confirmation
router.include_router(intraday_confirmation.router, prefix="/intraday-confirmation", tags=["Intraday Confirmation"])
from .endpoints import signal_center
router.include_router(signal_center.router, prefix="/signal-center", tags=["Signal Center"])

from .endpoints import options_intelligence
router.include_router(options_intelligence.router, prefix="/options-intelligence", tags=["Options Intelligence"])

from .endpoints import stock_strategies, performance, factors
router.include_router(factors.router, prefix="/factors", tags=["Factors"])
router.include_router(performance.router, prefix="/performance", tags=["Strategy Performance"])
from .endpoints import market_heatmap

router.include_router(market_heatmap.router, prefix="/market-heatmap", tags=["Market Heatmap"])

router.include_router(stock_strategies.router, prefix="/stock-strategies", tags=["Stock Strategies"])

from .endpoints import holdings_review
router.include_router(holdings_review.router, prefix="/holdings-review", tags=["Holdings Review"])

from .endpoints import intraday_options

router.include_router(intraday_options.router, prefix="/intraday-options", tags=["Intraday Options"])

from .endpoints import prediction_markets
router.include_router(prediction_markets.router, prefix='/prediction-markets', tags=['Prediction Markets'])

from .endpoints import crypto_strategy
router.include_router(crypto_strategy.simulation_router, prefix="/crypto/simulation", tags=["Crypto Simulation"])
router.include_router(crypto_strategy.router, prefix="/crypto/strategy", tags=["Crypto Strategy"])

from .endpoints import paper_trade
router.include_router(paper_trade.router, prefix="/crypto/paper-trade", tags=["Binance Demo"])

from .endpoints import live_trade
router.include_router(live_trade.router, prefix="/crypto/live-trade", tags=["Binance Live"])

from .endpoints import style_ratios

router.include_router(style_ratios.router, prefix="/style-ratios", tags=["Style Ratios"])
