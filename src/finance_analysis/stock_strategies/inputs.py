"""Bulk persisted inputs, frozen membership and bounded in-memory sharing."""

from dataclasses import replace
from datetime import date, timedelta
from hashlib import sha256
import json

from finance_analysis.database.repositories.stock_strategies import StockStrategyRepository
from finance_analysis.database.repositories.universe import UniverseRepository, UniverseResolver
from finance_analysis.market_review.trading_calendar import get_trading_days_between, get_upcoming_trading_days
from finance_analysis.stock_strategies.cn_raw_panel import raw_inputs
from finance_analysis.stock_strategies.features import DailyInputs, DataNotReady, etf_strength, indicators

BENCHMARKS = {"CN": "510300.SH", "US": "SPY.US"}


class InputLoader:
    def __init__(self, db_manager=None, resolver=None, repository=None):
        self.repo = repository or StockStrategyRepository(db_manager)
        self.resolver = resolver or UniverseResolver(UniverseRepository(self.repo.db))

    def freeze(self, market):
        stocks = self.resolver.resolve_universe("cn_trend" if market == "CN" else "us_trend")
        etfs = self.resolver.resolve_universe("cn_index_etf" if market == "CN" else "us_index_etf")
        breadth = self.resolver.resolve_universe("us_sp500") if market == "US" else stocks
        stock_codes = sorted(r.code for r in stocks if r.instrument_type == "STOCK" and r.listing_status == "ACTIVE")
        etf_codes = sorted(r.code for r in etfs if r.instrument_type == "ETF" and r.listing_status == "ACTIVE")
        if not stock_codes or not etf_codes or not breadth:
            raise DataNotReady("等待股票/ETF/广度Universe主数据同步")
        metadata = {r.code: dict(name=r.name, type=r.instrument_type) for r in (*stocks, *etfs, *breadth)}
        metadata.setdefault(BENCHMARKS[market], dict(name="沪深300ETF" if market == "CN" else "SPY", type="ETF"))
        frozen = dict(
            stocks=stock_codes,
            etfs=etf_codes,
            breadth=sorted(r.code for r in breadth if r.instrument_type == "STOCK"),
            instruments=metadata,
        )
        frozen["hash"] = sha256(json.dumps(frozen, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        return frozen

    def load(self, market, day, universe, anchor_dates=(), *, raw_db=False):
        data = self.load_daily(market, day, universe, anchor_dates, raw_db=raw_db)
        return self.with_context(data, raw_db=raw_db)

    def with_context(self, data, *, raw_db):
        if raw_db:
            return raw_inputs(data)
        regimes, etf_regime, etf_generated, trend40 = self.repo.market_context(data.market, data.day)
        stock_codes, etf_codes = set(data.stocks), set(data.etfs)
        trends = {}
        if trend40:
            # Old ETF Trend40 becomes local Trend20; old stock Trend60 becomes formal Trend40.
            trends = {
                20: {
                    code: row for code, row in etf_strength(data.features, data.benchmark).items() if code in etf_codes
                },
                40: {code: row for code, row in trend40.items() if code in stock_codes},
            }
        return replace(
            data,
            trends=trends,
            regimes=regimes,
            etf_regime=etf_regime,
            provenance=dict(
                data.provenance,
                etf_generated_at=etf_generated,
                trend_regimes=regimes,
                stock_trend_period=40,
                etf_strength="discovery_Trend20_RS20_frozen_stock_ETF_cross_section",
            ),
        )

    def load_daily(self, market, day, universe, anchor_dates=(), *, raw_db):
        start = day - timedelta(days=550)
        sessions = get_trading_days_between(market.lower(), start, day)[-270:]
        start = sessions[0] if sessions else start
        future = get_upcoming_trading_days(market.lower(), day, count=1)
        if not future or not sessions or sessions[-1] != day:
            raise DataNotReady("交易日历缺少当前或下一交易日")
        codes = sorted(set(universe["stocks"] + universe["etfs"] + universe["breadth"] + [BENCHMARKS[market]]))
        if len(codes) > 10000:
            raise DataNotReady("冻结范围超过10000证券的计算预算，请核对Universe配置")
        anchors = set(anchor_dates) | {d.isoformat() for d in sessions[-2:]}
        features, prices = {}, {}
        digest = sha256()
        for code, rows in self.repo.daily_groups(codes, start, day):
            if rows:
                features[code] = indicators(rows, sessions, raw_db=raw_db)
                prices[code] = {r["date"].isoformat(): r["close"] for r in rows if r["date"].isoformat() in anchors}
                digest.update(json.dumps([code, rows], default=str, sort_keys=True).encode())
        older_anchors = sorted(date.fromisoformat(d) for d in anchors if d and d < start.isoformat())
        if older_anchors:
            for code, anchor_date, close in self.repo.anchor_prices(codes, older_anchors):
                prices.setdefault(code, {})[anchor_date.isoformat()] = close
                digest.update(json.dumps([code, str(anchor_date), close]).encode())
        ready = sum(bool(features.get(c, {}).get("valid")) for c in universe["stocks"])
        coverage = ready / len(universe["stocks"])
        if coverage < 0.98:
            raise DataNotReady(f"{day}股票收盘覆盖率{coverage:.1%}，要求至少98%")
        etf_ready = sum(bool(features.get(c, {}).get("valid")) for c in universe["etfs"])
        if etf_ready / len(universe["etfs"]) < 0.98:
            raise DataNotReady(f"{day}ETF收盘覆盖不足98%")
        return DailyInputs(
            market=market,
            day=day,
            next_day=future[0],
            month_end=future[0].month != day.month,
            features=features,
            instruments=universe["instruments"],
            stocks=tuple(universe["stocks"]),
            etfs=tuple(universe["etfs"]),
            breadth_codes=tuple(universe["breadth"]),
            prices=prices,
            benchmark=BENCHMARKS[market],
            provenance=dict(
                universe_hash=universe["hash"],
                price_window_hash=digest.hexdigest(),
                anchor_dates=sorted(d for d in anchors if d),
                window_start=start.isoformat(),
                window_end=day.isoformat(),
                coverage=coverage,
                benchmark=BENCHMARKS[market],
            ),
        )
