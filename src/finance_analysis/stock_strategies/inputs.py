"""Daily synchronization scope, strategy-owned prices and bounded in-memory sharing."""

from dataclasses import replace
from datetime import date, timedelta
from hashlib import sha256
import json

from finance_analysis.database.repositories.stock_strategies import StockStrategyRepository
from finance_analysis.database.repositories.universe import (
    UniverseComposition, UniverseRepository, UniverseResolver, resolve_daily_sync_scope,
)
from finance_analysis.market_review.trading_calendar import (
    get_market_now, get_trading_days_between, get_upcoming_trading_days,
)
from finance_analysis.stock_strategies.cn_raw_panel import raw_inputs
from finance_analysis.stock_strategies.features import DailyInputs, DataNotReady, etf_strength, indicators

SAFE = {"GLD.US": "SPDR黄金ETF", "TLT.US": "iShares 20年期以上美国国债ETF", "LQD.US": "iShares投资级公司债ETF"}
BENCHMARKS = {"CN": "510300.SH", "US": "SPY.US"}


class InputLoader:
    def __init__(self, db_manager=None, resolver=None, repository=None, market_data=None):
        self.market_data = market_data
        self.repo = repository or StockStrategyRepository(db_manager)
        self.resolver = resolver or UniverseResolver(UniverseRepository(self.repo.db))

    def freeze(self, market):
        """Snapshot the public sync scope for this session, before checking available prices."""
        composition = UniverseComposition()
        daily = resolve_daily_sync_scope(market, self.resolver, composition=composition)
        groups = composition.members
        # Several US sector ETFs are classified as STOCK by the upstream directory.
        stocks = {r.code for r in daily if r.instrument_type == "STOCK" and r.code in composition.index_codes}
        funds = groups.get(f"{market.lower()}_index_etf", set())
        etfs = {r.code for r in daily if r.code in funds and r.instrument_type == "ETF"}
        breadth = stocks & groups.get("us_sp500", set()) if market == "US" else stocks
        if not stocks or not etfs or not breadth:
            raise DataNotReady("等待日线同步池、指数ETF或广度成分同步")
        metadata = {r.code: dict(name=r.name, type=r.instrument_type) for r in daily}
        metadata.setdefault(BENCHMARKS[market], dict(name="沪深300ETF" if market == "CN" else "SPY", type="ETF"))
        frozen = dict(
            source=f"{market.lower()}_daily_sync",
            stocks=sorted(stocks),
            etfs=sorted(etfs),
            breadth=sorted(breadth),
            instruments=metadata,
        )
        if market == "CN":
            frozen["csi800"] = sorted(stocks & (groups.get("cn_csi300", set()) | groups.get("cn_csi500", set())))
        else:
            frozen["nasdaq100"] = sorted(stocks & groups.get("us_nasdaq100", set()))
            if not frozen["nasdaq100"]:
                raise DataNotReady("等待日线同步池内纳指100成分")
            frozen["safe_etfs"] = sorted(SAFE)
        frozen["hash"] = sha256(json.dumps(frozen, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        observed = composition.observed_at
        if observed:
            frozen["observed_date"] = get_market_now(market.lower(), observed).date().isoformat()
        return frozen

    def load(self, market, day, universe, anchor_dates=(), *, raw_db=False):
        data = self.load_daily(market, day, universe, anchor_dates, raw_db=raw_db)
        return self.with_context(data, raw_db=raw_db)

    def with_context(self, data, *, raw_db):
        if raw_db:
            from .evolution import scores
            from .us_raw import raw_inputs_us

            enriched = raw_inputs_us(data) if data.market == "US" else raw_inputs(data)
            enriched.trends["evolution"] = scores(data)
            enriched.provenance.update(formula="2026-12-22-evolution-3markets")
            return enriched
        if data.safe_etfs and data.etfs:
            etf_ready = sum(bool(data.features.get(c, {}).get("valid")) for c in data.etfs)
            if etf_ready / len(data.etfs) < 0.98:
                raise DataNotReady(f"{data.day}ETF收盘覆盖不足98%")
        regimes, etf_regime, etf_generated, trend40 = self.repo.market_context(data.market, data.day)
        stock_codes, etf_codes = set(data.stocks), set(data.etfs)
        trends = {}
        if trend40:
            original = stock_codes | etf_codes | set(data.breadth_codes) | {data.benchmark}
            legacy = {c: f for c, f in data.features.items() if c in original}
            # Old ETF Trend40 becomes local Trend20; old stock Trend60 becomes formal Trend40.
            trends = {
                20: {code: row for code, row in etf_strength(legacy, data.benchmark).items() if code in etf_codes},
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
        public = set(codes)
        metadata = dict(universe["instruments"])
        extra, safe = (), ()
        if raw_db:
            key = "csi800" if market == "CN" else "nasdaq100"
            extra = tuple(universe.get(key, ()))
            if market == "US":
                safe = tuple(universe.get("safe_etfs", SAFE))
                for code in safe:
                    metadata.setdefault(code, dict(name=SAFE.get(code), type="ETF"))
            codes = sorted(set(codes).union(extra, safe))
        # Execution-only symbols never enlarge the stock/ETF ranking or coverage denominators.
        custom = {c: item for c, item in universe.get("custom", {}).items() if c not in public}
        for code, item in custom.items():
            metadata.setdefault(code, item)
        codes = sorted(set(codes).union(custom))
        if len(codes) > 10000:
            raise DataNotReady("策略范围超过10000证券的计算预算，请核对Universe配置")
        anchors = set(anchor_dates) | {d.isoformat() for d in sessions[-2:]}
        features, prices = {}, {}
        digest = sha256()

        def consume(code, rows):
            if rows:
                features[code] = indicators(rows, sessions, raw_db=raw_db)
                prices[code] = {r["date"].isoformat(): r["close"] for r in rows if r["date"].isoformat() in anchors}
                digest.update(json.dumps([code, rows], default=str, sort_keys=True).encode())

        cached = {}
        for code, rows in self.repo.daily_groups(codes, start, day):
            if code in custom:
                cached[code] = rows
            else:
                consume(code, rows)
        older_anchors = sorted(date.fromisoformat(d) for d in anchors if d and d < start.isoformat())
        # Query historical marks before falling back. A remote window must supply its own marks.
        required_marks = {
            code: {d for d in older_anchors if d.isoformat() in marks}
            for code, marks in universe.get("custom_anchors", {}).items()
        }
        if older_anchors:
            for code, anchor_date, close in self.repo.anchor_prices(codes, older_anchors):
                if code in custom:
                    if anchor_date in required_marks.get(code, ()):
                        cached.setdefault(code, []).append(dict(date=anchor_date, close=close))
                    continue
                prices.setdefault(code, {})[anchor_date.isoformat()] = close
                digest.update(json.dumps([code, str(anchor_date), close]).encode())
        remote, errors = {}, {}
        if custom:
            from .custom_prices import custom_prices

            remote, errors = custom_prices(
                custom, cached, sessions, self.market_data, older_anchors=required_marks,
            )
            for code in sorted(cached):
                consume(code, cached[code])
        ready = sum(bool(features.get(c, {}).get("valid")) for c in universe["stocks"])
        coverage = ready / len(universe["stocks"])
        if coverage < 0.98:
            raise DataNotReady(f"{day}股票收盘覆盖率{coverage:.1%}，要求至少98%")
        # Safe parking ETFs are optional even if also listed in the index ETF universe.
        required = set(universe["etfs"]).difference(safe)
        etf_ready = sum(bool(features.get(c, {}).get("valid")) for c in required)
        if required and etf_ready / len(required) < 0.98:
            raise DataNotReady(f"{day}ETF收盘覆盖不足98%")
        return DailyInputs(
            market=market,
            day=day,
            next_day=future[0],
            month_end=future[0].month != day.month,
            features=features,
            custom_errors=errors,
            instruments=metadata,
            csi800_codes=extra if market == "CN" else (),
            nasdaq100_codes=extra if market == "US" else (),
            safe_etfs=safe,
            stocks=tuple(universe["stocks"]),
            etfs=tuple(universe["etfs"]),
            breadth_codes=tuple(universe["breadth"]),
            prices=prices,
            benchmark=BENCHMARKS[market],
            provenance=dict(
                universe_hash=universe["hash"],
                universe_source=universe.get("source", "legacy"),
                universe_observed_date=universe.get("observed_date"),
                custom_price_sources=remote,
                **({"extended_hash": universe["extended_hash"]} if raw_db and "extended_hash" in universe else {}),
                price_window_hash=digest.hexdigest(),
                anchor_dates=sorted(d for d in anchors if d),
                window_start=start.isoformat(),
                window_end=day.isoformat(),
                coverage=coverage,
                benchmark=BENCHMARKS[market],
            ),
        )
