from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from finance_analysis.database.models.portfolio import PortfolioPosition
from finance_analysis.database.models.stock import Instrument
from finance_analysis.database.models.trend_following import TrendFollowingSnapshot
from finance_analysis.database.models.universe import UniverseMember
from finance_analysis.database.models.watch_list import WatchListItem
from finance_analysis.database.repositories.stock import InstrumentRepository
from finance_analysis.integrations.market_data import MarketDataService
from finance_analysis.interfaces.api.v1.endpoints import stocks
from finance_analysis.tasks.celery.jobs.business_profile_sync.service import sync_profiles
from finance_analysis.tasks.celery.jobs.business_profile_sync.tasks import profile_outcome


def test_profile_routing_and_shortening(monkeypatch):
    import akshare as ak

    service = MarketDataService()
    monkeypatch.setattr(ak, "stock_zyjs_ths", lambda symbol: pd.DataFrame([{"股票代码": "000001", "主营业务": "错配"}]))
    monkeypatch.setattr(ak, "stock_profile_cninfo", lambda symbol: pd.DataFrame([{"A股代码": symbol, "主营业务": "造纸。"}]))
    assert service.get_business_profile("002078.SZ") == ("造纸。", "akshare_cninfo")
    lb = service.registry.get("longbridge").provider
    yf = service.registry.get("yfinance").provider
    monkeypatch.setattr(lb, "fetch_business_profile", Mock(side_effect=["开发软件。其他信息。", TimeoutError(), None]))
    monkeypatch.setattr(yf, "fetch_business_profile", Mock(side_effect=["Apple Inc. designs phones. It sells them.", ""]))
    assert service.get_business_profile("700.HK") == ("开发软件。", "longbridge")
    assert service.get_business_profile("AAPL.US") == ("Apple Inc. designs phones.", "yfinance")
    assert service.get_business_profile("NONE.US") is None


def test_due_priority_refresh_and_merge():
    engine = create_engine("sqlite://")
    for model in (Instrument, WatchListItem, PortfolioPosition, UniverseMember, TrendFollowingSnapshot):
        model.__table__.create(engine)
    sessions = sessionmaker(engine)
    repo = InstrumentRepository(SimpleNamespace(get_session=sessions, session_scope=sessions.begin))
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    with sessions.begin() as session:
        for code, kind in (("MSFT.US", "STOCK"), ("AAPL.US", "STOCK"), ("SPY.US", "ETF")):
            session.add(Instrument(code=code, name=code, market="US", instrument_type=kind,
                                   instrument_metadata={"classification": {"industry": "Technology"}}))
        session.add(Instrument(code="QQQ.US", name="纳指 100 ETF - Invesco", market="US", instrument_type="STOCK"))
        session.add(Instrument(code="NFLX.US", name="Netflix", market="US", instrument_type="STOCK"))
        session.add(WatchListItem(code="MSFT.US", uid=1, market_type="US"))
    assert repo.due_business_profiles("US", now, 5) == ["MSFT.US", "AAPL.US", "NFLX.US"]
    assert repo.save_business_profiles({"MSFT.US": ("开发软件。", "longbridge")}, now) == 1
    assert repo.due_business_profiles("US", now + timedelta(days=29), 3) == ["AAPL.US", "NFLX.US"]
    due = now + timedelta(days=30)
    assert repo.due_business_profiles("US", due, 1) == ["MSFT.US"]
    assert repo.save_business_profiles({"MSFT.US": None}, due) == 0
    assert repo.due_business_profiles("US", due, 1) == ["AAPL.US"]
    metadata = repo.get_by_code("MSFT.US").instrument_metadata
    assert metadata["classification"]["industry"] == "Technology"
    assert metadata["business_profile"]["text"] == "开发软件。"
    assert metadata["business_profile"]["observed_at"] == now.isoformat()


def test_batch_reports_partial_without_aborting_other_markets():
    repo = Mock()
    repo.due_business_profiles.side_effect = [["002078.SZ"], ["AAPL.US"], []]
    repo.save_business_profiles.side_effect = [0, 1]
    provider = Mock()
    provider.get_business_profile.side_effect = [None, ("制造手机。", "longbridge")]
    result = sync_profiles(repo, provider)
    assert result == {"attempted": 2, "saved": 1, "deferred": 0, "sources": {"longbridge": 1}}
    assert profile_outcome(result) is not None
    assert profile_outcome({"attempted": 0, "saved": 0, "deferred": 3}) is not None
    assert profile_outcome({"attempted": 0, "saved": 0, "deferred": 0}) is None


def test_profile_batch_api_is_exact_and_database_only(monkeypatch):
    repo = Mock()
    repo.get_by_codes.return_value = {
        "AAPL.US": SimpleNamespace(code="AAPL.US", instrument_type="STOCK", instrument_metadata={
            "business_profile": {"text": "制造手机。", "source": "longbridge", "observed_at": "2027-01-01T00:00:00Z"},
        }),
        "SPY.US": SimpleNamespace(code="SPY.US", instrument_type="ETF", instrument_metadata={}),
    }
    monkeypatch.setattr(stocks, "InstrumentRepository", lambda: repo)
    monkeypatch.setattr(stocks, "MarketDataService", Mock(side_effect=AssertionError("no remote reads")))
    app = FastAPI()
    app.include_router(stocks.router)
    with TestClient(app) as client:
        response = client.get("/business-profiles", params={"codes": ["AAPL.US", "SPY.US"]})
        assert response.status_code == 200
        assert [item["code"] for item in response.json()] == ["AAPL.US"]
        assert client.get("/business-profiles", params={"codes": ["AAPL.US"] * 101}).status_code == 422
    repo.get_by_codes.assert_called_once_with(["AAPL.US", "SPY.US"])
