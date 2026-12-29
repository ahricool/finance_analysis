"""Read-only adapters for the shared performance engine."""

from bisect import bisect_left
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, UTC, timedelta, time
from zoneinfo import ZoneInfo

from finance_analysis.core.time import coerce_aware_utc, utc_now
from finance_analysis.crypto_strategy.catalog import ACTIVE_CATALOG, CATALOG, DUAL_ALPHA_BETA, strategy_metadata
from finance_analysis.database.repositories import performance as repo
from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES, INITIAL_CAPITAL, definition
from finance_analysis.stocks.display import stock_label
from finance_analysis.factors.registry import REGISTRY
from . import backtest, exchange
from .metrics import Trade, UNKNOWN, calculate

ZONES = {"CN": "Asia/Shanghai", "US": "America/New_York", "options": "America/New_York", "contract": "UTC"}


def catalog():
    strategies = (
        [
            dict(
                key=k,
                market="contract",
                name=v["name"],
                research_id=strategy_metadata(k)["research_id"],
                research=backtest.contract_research(k),
                symbols=list(v["declared_symbols"]),
            )
            for k, v in ACTIVE_CATALOG.items()
        ]
        + [
            dict(
                key=s.key,
                market=m,
                name=s.name,
                research_id=s.source_id(m),
                research_url=backtest.STOCK_RESEARCH[s.key].get("research_url"),
                research={k: v for k, v in backtest.STOCK_RESEARCH[s.key].items() if k != "research_url"},
                symbols=[],
            )
            for s in ACTIVE_STRATEGIES
            for m in s.markets
        ]
        + [dict(key="intraday", market="options", name="日内期权 · 标的模拟", symbols=[])]
    )
    for item in strategies:
        market = item["market"]
        item["backtest_range"] = backtest.range_dates(market) if market != "options" else None
        item["factors"] = [
            dict(
                key=f.key,
                name=f.name,
                category=f.category,
                formula=f.formula,
                market="PERP" if market == "contract" else market,
            )
            for f in REGISTRY.values()
            if f"{market}/{item['key']}" in f.strategies
        ]
        item["core_factors"] = [factor["key"] for factor in item["factors"]]
    return strategies


def instant(stamp):
    return datetime.fromtimestamp(stamp / 1000, UTC)


def context(db, market, rows):
    """Benchmark regime known at entry. Skip missing and stale observations."""
    zone = ZoneInfo(ZONES[market])
    if not rows:
        return {}
    first = min(t.opened for t in rows)
    last = max(t.opened for t in rows)
    bars = [
        (instant(day).date() if market == "contract" else day, price)
        for day, price in repo.benchmark(db, market, first - timedelta(days=50), last)
    ]
    names = repo.names(db, {t.symbol for t in rows}) if market != "contract" else {}
    enriched = {}
    for t in rows:
        day = t.opened.astimezone(zone).date()
        idx = bisect_left(bars, (day,))
        regime = UNKNOWN
        contiguous = market != "contract" or (idx >= 21 and (day - bars[idx - 21][0]).days == 21)
        if (
            contiguous
            and idx >= 21
            and (day - bars[idx - 1][0]).days <= (1 if market == "contract" else 7)
            and bars[idx - 21][1] > 0
        ):
            move = bars[idx - 1][1] / bars[idx - 21][1] - 1
            regime = "上涨" if move >= 0.03 else "下跌" if move <= -0.03 else "震荡"
        name = None
        if market != "contract":
            name = stock_label(t.symbol, t.name).split(" - ", 1)[1]
            if name == "名称暂缺":
                name = stock_label(t.symbol, names.get(t.symbol)).split(" - ", 1)[1]
        enriched[t] = replace(t, regime=regime, name=name)
    return enriched


def simulated(db, key, start, end, symbol, warnings):
    from finance_analysis.crypto_strategy.dual_alpha_beta import fee_rate_for, SLIP_RATE
    from finance_analysis.crypto_strategy.simulation import INITIAL_EQUITY

    account, rows = repo.simulation(db, key, start, end, symbol)
    charges = defaultdict(list)
    if rows and key == DUAL_ALPHA_BETA:
        for event in repo.funding(db, key, rows):
            charges[event.symbol].append(event)
    for r in rows:
        if r.entry <= 0 or not r.quantity or r.exit is None or r.profit is None:
            warnings.add("缺少完整模拟成交的记录已跳过")
            continue
        perf = r.performance or {}
        gross = float(r.quantity * (r.exit - r.entry))
        fee = funding = slip = None
        if key == DUAL_ALPHA_BETA and (r.profile or {}).get("exit_fee") is not None:
            fee = float(abs(r.quantity) * r.entry * fee_rate_for(r.symbol)) + float(r.profile["exit_fee"])
            side = 1 if r.quantity > 0 else -1
            slip = float(
                abs(r.quantity) * SLIP_RATE * (r.entry / (1 + side * SLIP_RATE) + r.exit / (1 - side * SLIP_RATE))
            )
            if perf and not perf.get("scaled"):
                funding = 0.0
                for event in charges[r.symbol]:
                    if r.opened < event.timestamp <= r.closed:
                        if event.quantity * r.quantity <= 0 or abs(event.quantity) < abs(r.quantity):
                            funding = None
                            break
                        funding += float(event.cost * r.quantity / event.quantity)
        else:
            gross = float(r.profit)
        if key == DUAL_ALPHA_BETA and funding is None:
            warnings.add("双引擎旧账或多腿仓位缺少可分摊的资金费，收益仅含可核实的费用")
        move = gross / float(abs(r.quantity) * r.entry)
        mfe = perf.get("mfe")
        profile = r.profile or {}
        if mfe is None and profile.get("peak_price") and int(profile.get("peak_bar") or 0) > r.opened:
            # The model only advances peak_price on confirmed closes. A changed basis is ambiguous.
            if float(profile.get("lock_entry") or r.entry) == float(r.entry):
                peak = float(profile["peak_price"])
                if peak > 0:
                    mfe = max(0.0, (peak / float(r.entry) - 1) * (1 if r.quantity > 0 else -1))
        trade = Trade(
            r.symbol,
            instant(r.opened),
            instant(r.closed),
            float(r.quantity),
            float(r.entry),
            float(r.exit),
            gross,
            fee,
            funding,
            slip,
            max(mfe, move) if mfe is not None else None,
            min(perf["mae"], move) if "mae" in perf else None,
            1,
            perf.get("reason", UNKNOWN),
            r.reason or UNKNOWN,
        )
        yield (
            (
                "simulation",
                perf.get("version", UNKNOWN),
                "fixed",
                None,
                float(INITIAL_EQUITY),
                instant(account.started),
                instant(account.evaluated) + timedelta(milliseconds=1),
            ),
            trade,
        )


def stocks(db, key, market, start, end, symbol, warnings):
    spec = definition(key, market, backtest.LEDGER_STRATEGIES)
    if spec is None:
        raise ValueError("策略或市场不存在")
    days = repo.stock(db, key, market, start, end, version=spec.version)
    if days:
        last = datetime.combine(days[-1][0] + timedelta(days=1), time(), ZoneInfo(ZONES[market])).astimezone(UTC)
        yield from stock_version(days, spec.version, market, start, min(end, last), symbol, warnings)


def stock_version(days, version, market, start, end, symbol, warnings):
    opened = {}
    zone = ZoneInfo(ZONES[market])
    since = None
    for day, fills, positions in days:
        at = datetime.combine(day, time(9, 30), zone).astimezone(UTC)
        since = since or at
        for f in fills or []:
            code = f["code"]
            if symbol and code != symbol:
                continue
            if f["action"] == "BUY":
                opened[code] = (at, f, [])
                continue
            prior = opened.pop(code, None)
            if not start <= at < end:
                continue
            if not prior or f.get("pnl") is None or not f["quantity"]:
                warnings.add("已跳过缺少开仓或结算证据的股票成交")
                continue
            date, buy, moves = prior
            qty = f["quantity"]
            fee = f.get("fee", 0) + buy.get("fee", 0)
            gross = f["pnl"] + fee
            entry = f["price"] - gross / qty
            if moves:
                moves.extend([0.0, f["price"] / entry - 1])
            trade = Trade(
                code,
                date,
                at,
                qty,
                entry,
                f["price"],
                gross,
                fee=fee if "fee" in f else None,
                entry_score=buy.get("entry_score"),
                factor_bucket=buy.get("factor_bucket", UNKNOWN),
                leverage=1,
                mfe=max(moves) if moves else None,
                mae=min(moves) if moves else None,
                name=f.get("name") or buy.get("name"),
                entry_reason="、".join(buy["reasons"]) or UNKNOWN,
                exit_reason="、".join(f["reasons"]) or UNKNOWN,
            )
            yield ("simulation", version, "fixed", None, INITIAL_CAPITAL, since, end), trade
        for code, pos in (positions or {}).items():
            if code in opened and pos.get("mark_date") == day.isoformat() and pos.get("entry_price", 0) > 0:
                opened[code][2].append(pos["mark"] / pos["entry_price"] - 1)


def options(db, start, end, symbol, warnings):
    for row in repo.options(db, start, end, symbol):
        p = row.payload
        if (
            not p.get("entry_at")
            or not p.get("exit_at")
            or not p.get("entry_price")
            or not p.get("exit_price")
            or p.get("side") not in (-1, 1)
        ):
            warnings.add("缺少时间、价格或方向的模拟记录已跳过")
            continue
        if p.get("estimated"):
            warnings.add("已剔除估算退出")
            continue
        try:
            opened, closed = (datetime.fromisoformat(p[k]) for k in ("entry_at", "exit_at"))
            if opened.tzinfo is None or closed.tzinfo is None or closed < opened:
                raise ValueError
        except (ValueError, TypeError):
            warnings.add("缺少有效时区或时序异常的模拟记录已跳过")
            continue
        opened, closed = opened.astimezone(UTC), closed.astimezone(UTC)
        gain = (p["exit_price"] - p["entry_price"]) * p["side"]
        trade = Trade(
            row.symbol,
            opened,
            closed,
            p["side"],
            p["entry_price"],
            p["exit_price"],
            gain,
            mfe=max(p["peak_gain"], gain) / p["entry_price"] if "peak_gain" in p else None,
            mae=min(p["trough_gain"], gain) / p["entry_price"] if "trough_gain" in p else None,
            entry_reason=p.get("kind") or UNKNOWN,
            exit_reason=p.get("exit_reason") or UNKNOWN,
        )
        yield ("simulation", str(p.get("version", UNKNOWN)), "unknown", None, None, start, end), trade


def sources(db, market, key, start, end, symbol, venues, warnings):
    for env in venues:
        if env == "backtest":
            since, until, base = backtest.window(market)
            source = backtest.ledger_version(market, key)
            for mode in ("fixed", "flexible") if market == "contract" else ("fixed",):
                for trade in backtest.history(market, key, mode, start, end, symbol):
                    yield (env, source, mode, None, base, since, until), trade
        elif market == "options":
            yield from options(db, start, end, symbol, warnings)
        elif market in ("CN", "US"):
            yield from stocks(db, key, market, start, end, symbol, warnings)
        elif env == "simulation":
            yield from simulated(db, key, start, end, symbol, warnings)
        else:
            for period, commands, records, samples in repo.exchange(db, env, key, start, end, symbol):
                base = float(period.start_equity) if period.start_equity > 0 else None
                for version, mode, trade in exchange.replay(commands, records, samples, warnings):
                    yield (
                        (
                            env,
                            version,
                            mode,
                            period.id,
                            base,
                            coerce_aware_utc(period.started_at),
                            coerce_aware_utc(period.ended_at) or end,
                        ),
                        trade,
                    )


def report(db, *, market, key, start, end, symbol="", environment="all", admin=False):
    if not (
        (market == "contract" and key in CATALOG)
        or (market == "options" and key == "intraday")
        or definition(key, market, backtest.LEDGER_STRATEGIES)
    ):
        raise ValueError("策略或市场不存在")
    venues = ["simulation", "backtest"] if market != "options" else ["simulation"]
    if admin and market == "contract":
        venues.extend(["paper", "live"])
    if environment != "all":
        if environment not in venues:
            raise ValueError("此环境不可用")
        venues = [environment]
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("统计区间需要时区")
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    limit = 1830 if environment == "backtest" else 366
    if not timedelta(0) < end - start <= timedelta(days=limit, hours=1):
        raise ValueError(f"请选择不超过 {limit} 天的有效区间")
    end = min(end, utc_now())
    warnings = set()
    groups = defaultdict(list)
    if start < end:
        count = 0
        for group, trade in sources(db, market, key, start, end, symbol.strip().upper(), venues, warnings):
            if start <= trade.closed < end:
                count += 1
                if count > 5000:
                    raise ValueError("超过 5,000 条平仓明细，请缩小日期范围或指定标的")
                groups[group].append(trade)
    rows = [t for group, trades in groups.items() if group[0] != "backtest" for t in trades]
    enriched = context(db, market, rows)
    reports = []
    for (env, version, mode, period, base, since, until), trades in groups.items():
        scoped = trades if env == "backtest" else [enriched[t] for t in trades]
        result = calculate(scoped, base, max(start, since), min(end, until))
        if result:
            reports.append(dict(environment=env, version=version, mode=mode, period=period, **result))
    reports.sort(key=lambda s: (venues.index(s["environment"]), -s["trades"][0]["closed"].timestamp(), s["mode"]))
    return dict(
        currency={"contract": "USDT", "CN": "CNY", "US": "USD", "options": "USD/股"}[market],
        environments=venues,
        reports=reports,
        warnings=sorted(warnings),
    )
