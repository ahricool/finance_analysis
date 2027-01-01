# -*- coding: utf-8 -*-
"""
===================================
股票数据接口
===================================

职责：
1. GET /api/v1/stocks/search 证券主数据轻量搜索
2. GET /api/v1/stocks/{code}/quote 实时行情接口
3. GET /api/v1/stocks/{code}/history 历史行情接口
"""

import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from finance_analysis.database.repositories.universe import UniverseRepository
from finance_analysis.database.repositories.industry_strength import IndustryStrengthRepository
from finance_analysis.database.models.stock import Instrument  # pragma: allowlist secret
from finance_analysis.database.repositories.stock import InstrumentRepository  # pragma: allowlist secret

from finance_analysis.interfaces.api.v1.schemas.stocks import (
    BusinessProfile,
    InstrumentSearchItem,
    InstrumentSearchResponse,
    KLineData,
    StockClassificationResponse,
    StockMemberships,
    StockHistoryResponse,
    StockInstrumentInfo,
    StockQuote,
)
from finance_analysis.integrations.market_data import MarketDataService
from finance_analysis.integrations.market_data.normalizer import canonical_symbol
from finance_analysis.interfaces.api.v1.schemas.common import ErrorResponse
from finance_analysis.stocks.industry_etf_service import StockETFProxyService
from finance_analysis.stocks.service import StockService

logger = logging.getLogger(__name__)

router = APIRouter()


def _instrument_match_type(row: Instrument, keyword: str) -> str:
    needle = str(keyword or "").strip().upper()
    code = str(row.code or "").upper()
    native_code = str(row.native_code or "").upper()
    if code == needle or native_code == needle:
        return "exact"
    if code.startswith(needle) or native_code.startswith(needle):
        return "prefix"
    return "fuzzy"


@router.get("/business-profiles", summary="批量读取已同步的主营业务")
def business_profiles(codes: list[str] = Query(..., min_length=1, max_length=100)) -> list[BusinessProfile]:
    rows = InstrumentRepository().get_by_codes(codes)
    return [
        BusinessProfile(code=row.code, **profile)
        for row in rows.values()
        if row.instrument_type == "STOCK" and (profile := (row.instrument_metadata or {}).get("business_profile"))
    ]


@router.get(
    "/search",
    response_model=InstrumentSearchResponse,
    summary="搜索证券主数据",
    description="按代码、native code 或名称搜索 ACTIVE 的 CN/US/HK 标的，精确代码优先。",
)
def search_instruments(
    q: str = Query(..., min_length=1, max_length=64, description="代码、native code 或名称"),
    limit: int = Query(10, ge=1, le=50, description="返回条数"),
    market: Literal["CN", "US", "HK"] | None = Query(None, description="限定市场"),
) -> InstrumentSearchResponse:
    options = {"limit": limit}
    if market is not None:
        options["markets"] = [market]
    rows = InstrumentRepository().search_instruments(q, **options)
    return InstrumentSearchResponse(
        items=[
            InstrumentSearchItem(
                code=row.code,
                native_code=row.native_code,
                name=row.name,
                market=row.market,
                instrument_type=row.instrument_type,
                match_type=_instrument_match_type(row, q),
            )
            for row in rows
        ]
    )


@router.get(
    "/{stock_code}/info",
    response_model=StockInstrumentInfo,
    responses={404: {"description": "股票不存在", "model": ErrorResponse}},
    summary="获取证券静态信息",
    description="优先读取证券主数据；数据库缺失时自动回退市场数据 Provider。",
)
def get_stock_info(stock_code: str) -> StockInstrumentInfo:
    try:
        code = canonical_symbol(stock_code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result = MarketDataService().get_instrument_info([code])
    info = result.data.get(code)
    if info is None:
        detail = result.failed_symbols.get(code) or f"未找到股票 {code} 的静态信息"
        raise HTTPException(status_code=404, detail=detail)
    return StockInstrumentInfo(
        code=info.symbol,
        name=info.name,
        market=info.market.value,
        provider=info.provider,
        currency=info.currency,
        exchange=info.exchange,
        instrument_type=info.instrument_type,
    )


@router.get(
    "/{stock_code}/classification",
    response_model=StockClassificationResponse,
    responses={404: {"description": "股票不存在", "model": ErrorResponse}},
    summary="获取个股当前所属指数、行业与关联ETF",
    description="只读指数、周同步行业与ETF轮动池，按静态映射返回行业代理ETF，不代表真实持仓。",
)
def get_stock_classification(stock_code: str) -> StockClassificationResponse:
    try:
        code = canonical_symbol(stock_code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    instruments = InstrumentRepository()
    instrument = instruments.get_by_code(code)
    if instrument is None:
        raise HTTPException(status_code=404, detail=f"未找到股票 {code} 的静态信息")
    industries = IndustryStrengthRepository().stock_memberships(code) if instrument.market == "CN" else []
    if instrument.market == "US":
        classification = (getattr(instrument, "instrument_metadata", None) or {}).get("classification", {})
        if classification.get("industry") and classification.get("observed_at"):
            industries = [{"code": f"yahoo:{classification['industry']}",
                           "name": f"{classification['sector']} / {classification['industry']}",
                           "members_observed_at": classification["observed_at"]}]
    return StockClassificationResponse(
        code=instrument.code,
        market=instrument.market,
        **StockETFProxyService(instruments).resolve(instrument, industries),
        memberships=StockMemberships(
            indices=UniverseRepository().list_index_memberships(code),
            industries=industries,
        ),
    )


@router.get(
    "/{stock_code}/quote",
    response_model=StockQuote,
    responses={
        200: {"description": "行情数据"},
        404: {"description": "股票不存在", "model": ErrorResponse},
        500: {"description": "服务器错误", "model": ErrorResponse},
    },
    summary="获取股票实时行情",
    description="获取指定股票的最新行情数据"
)
def get_stock_quote(stock_code: str) -> StockQuote:
    """
    获取股票实时行情
    
    获取指定股票的最新行情数据
    
    Args:
        stock_code: 股票代码（如 600519、00700、AAPL）
        
    Returns:
        StockQuote: 实时行情数据
        
    Raises:
        HTTPException: 404 - 股票不存在
    """
    try:
        service = StockService()
        
        # 使用 def 而非 async def，FastAPI 自动在线程池中执行
        result = service.get_realtime_quote(stock_code)
        
        if result is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "not_found",
                    "message": f"未找到股票 {stock_code} 的行情数据"
                }
            )
        
        return StockQuote(
            stock_code=result.get("stock_code", stock_code),
            stock_name=result.get("stock_name"),
            current_price=result.get("current_price", 0.0),
            change=result.get("change"),
            change_percent=result.get("change_percent"),
            open=result.get("open"),
            high=result.get("high"),
            low=result.get("low"),
            prev_close=result.get("prev_close"),
            volume=result.get("volume"),
            amount=result.get("amount"),
            update_time=result.get("update_time")
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"获取实时行情失败: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={
                "error": "internal_error",
                "message": f"获取实时行情失败: {str(e)}"
            }
        )


@router.get(
    "/{stock_code}/history",
    response_model=StockHistoryResponse,
    responses={
        200: {"description": "历史行情数据"},
        422: {"description": "不支持的周期参数", "model": ErrorResponse},
        500: {"description": "服务器错误", "model": ErrorResponse},
    },
    summary="获取股票历史行情",
    description="获取指定股票的历史 K 线数据"
)
def get_stock_history(
    stock_code: str,
    period: str = Query("daily", description="K 线周期", pattern="^(daily|weekly|monthly)$"),
    days: int = Query(30, ge=1, le=365, description="获取天数")
) -> StockHistoryResponse:
    """
    获取股票历史行情
    
    获取指定股票的历史 K 线数据
    
    Args:
        stock_code: 股票代码
        period: K 线周期 (daily/weekly/monthly)
        days: 获取天数
        
    Returns:
        StockHistoryResponse: 历史行情数据
    """
    try:
        service = StockService()
        
        # 使用 def 而非 async def，FastAPI 自动在线程池中执行
        result = service.get_history_data(
            stock_code=stock_code,
            period=period,
            days=days
        )
        
        # 转换为响应模型
        data = [
            KLineData(
                date=item.get("date"),
                open=item.get("open"),
                high=item.get("high"),
                low=item.get("low"),
                close=item.get("close"),
                volume=item.get("volume"),
                amount=item.get("amount"),
                change_percent=item.get("change_percent")
            )
            for item in result.get("data", [])
        ]
        
        return StockHistoryResponse(
            stock_code=stock_code,
            stock_name=result.get("stock_name"),
            period=period,
            data=data
        )
    
    except ValueError as e:
        # period 参数不支持的错误（如 weekly/monthly）
        raise HTTPException(
            status_code=422,
            detail={
                "error": "unsupported_period",
                "message": str(e)
            }
        )
    except Exception as e:
        logger.exception(f"获取历史行情失败: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail={
                "error": "internal_error",
                "message": f"获取历史行情失败: {str(e)}"
            }
        )
