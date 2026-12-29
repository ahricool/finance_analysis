"""A single as-of replay drives overview, charts, event studies and publication."""

import json
import logging
from hashlib import sha256
from uuid import uuid4

from finance_analysis.core.time import utc_now
from finance_analysis.database.models.style_ratios import StylePair, StylePreference
from finance_analysis.database.repositories import style_ratios as repo
from finance_analysis.database.repositories.universe import (
    UniverseResolver,
    resolve_daily_sync_scope,
)
from finance_analysis.database.session import get_db

from .catalog import NAMES, VERSION, definition
from .data import coverage_report, load, maintain, target
from .evaluation import compare, evaluate, simulate
from .indicators import indicators
from .periods import holding_periods
from .signals import signals

logger = logging.getLogger(__name__)


def universe(pairs):
    return {c for pair in pairs for c in pair.config["signals"]}


def parameters(cfg):
    # A copy with a different display name or preferred rule shares the replay.
    return tuple(json.dumps(cfg.get(k)) for k in ("signals", "lower", "upper", "stop", "confirm"))


def materialize(batch, cfg):
    days, next_day, values, coverage = batch
    legs = [coverage[c] for c in cfg["signals"]]
    a, b = [values[c] for c in cfg["signals"]]
    first = next((i for i, d in enumerate(days) if d in a and d in b), len(days))
    points = indicators(days[first:], a, b)
    prices = {p["day"]: (p["a"], p["b"]) for p in points if p["ratio"]}
    if prices:
        base = next(iter(prices.values()))
        for p in points:
            p.update(
                norm_a=p["a"] / base[0] * 100 if p["a"] else None, norm_b=p["b"] / base[1] * 100 if p["b"] else None
            )
    version = sha256(json.dumps([VERSION, legs, parameters(cfg), prices], sort_keys=True).encode()).hexdigest()[:16]
    return points, prices, legs, VERSION + "/" + version, next_day


def research(material, cfg, rule, *, entries=None):
    points, prices, legs, version, next_day = material
    rows, events = signals(points, rule, cfg, next_day)
    stats = simulate(rows, events, prices, rule, entries=entries)
    groups = evaluate(events, [p["day"] for p in points], prices)
    actual = next(reversed(prices), None)
    return dict(
        rule=rule,
        version=version,
        actual=actual,
        legs=legs,
        current=rows[-1] if rows else None,
        spark=[p["ratio"] for p in rows[-60:]],
        stats=stats,
        points=rows,
        events=events,
        groups=groups,
    )


def compact(result):
    return {k: v for k, v in result.items() if k not in {"points", "events", "groups"}}


def card(pair, pref, end, summary, history=False, selected=None):
    cfg = pair.config
    rule = selected or (pref.rule if pref and pref.rule in cfg["rules"] else cfg["rule"])
    view = (summary or {}).get(rule, {})
    legs = view.get("legs") or [
        dict(
            code=c,
            name=NAMES.get(c) or cfg.get("names", {}).get(c, "名称暂缺"),
            native=c,
            source="",
            first=None,
            last=None,
            gaps=0,
        )
        for c in cfg["signals"]
    ]
    issue = None if history else pair.issue
    if not view:
        issue = issue or ("计算中" if pair.uid else "尚未初始化")
    elif view["actual"] != str(end):
        missing = "、".join(
            f"{l['code']} - {l['name']}（{l['last'] or '无历史'}）" for l in legs if l["last"] != str(end)
        )
        issue = issue or f"行情滞后或缺失 · {missing}"
    return dict(
        key=pair.key,
        config=cfg,
        private=pair.uid is not None,
        rule=rule,
        legs=legs,
        favorite=bool(pref and pref.favorite),
        subscribed=bool(pref and pref.since),
        target=str(end),
        actual=view.get("actual"),
        version=view.get("version"),
        issue=issue,
        updated=None if history else pair.updated,
        current=view.get("current"),
        spark=view.get("spark", []),
    )


def overview(s, uid, market, as_of=None):
    end = target(market, as_of)
    pairs = repo.visible(s, uid, market=market)
    batch = load(s, market, universe(p for p, _ in pairs), end) if as_of else None
    items = []
    for pair, pref in pairs:
        summary = pair.summary
        if batch:
            rule = pref.rule if pref and pref.rule else pair.config["rule"]
            summary = {rule: compact(research(materialize(batch, pair.config), pair.config, rule))}
        items.append(card(pair, pref, end, summary, bool(batch)))
    return dict(target=str(end), items=items)


def detail(s, pair, pref, rule, as_of, start=None, performance=False):
    cfg = pair.config
    end = target(pair.market, as_of)
    batch = load(s, pair.market, set(cfg["signals"]), end)
    material = materialize(batch, cfg)
    if performance:
        return dict(version=material[3], **compare(*material[:2], cfg, str(start) if start else None))
    rule = rule or (pref.rule if pref else None) or cfg["rule"]
    entries = {}
    result = research(material, cfg, rule, entries=entries)
    periods = holding_periods(result["points"], entries, rule)
    info = card(pair, pref, end, {rule: compact(result)}, bool(as_of), rule)
    return {**info, **result, "periods": periods}


def save(s, uid, body, pair=None):
    cfg = definition(
        body.market, body.a, body.b, body.name, "个人", body.rule, body.lower, body.upper, body.confirm, body.stop
    )
    if body.rule not in cfg["rules"] or (body.stop is not None and "staged" not in cfg["rules"]):
        raise ValueError("规则与标的或阈值不匹配")
    allowed = {
        i.code: i.name for i in resolve_daily_sync_scope(body.market, UniverseResolver()) if i.instrument_type == "ETF"
    }
    if not set(cfg["signals"]) <= allowed.keys():
        raise ValueError("仅支持本市场日线同步池中的有效 ETF")
    batch = load(s, body.market, set(cfg["signals"]), target(body.market))
    if not materialize(batch, cfg)[1]:
        raise ValueError("缺少共同有效的 ETF 日线")
    cfg["names"] = {c: allowed[c] or "名称暂缺" for c in cfg["signals"]}
    if (
        pair
        and pair.config["signals"] == cfg["signals"][::-1]
        and body.lower is not None
        and (body.lower, body.upper) == (pair.config["lower"], pair.config["upper"])
    ):
        raise ValueError("交换方向后请重新设置固定阈值")
    if not pair:
        pair = StylePair(key=f"{body.market.lower()}_{uuid4().hex}", uid=uid, market=body.market)
        s.add(pair)
    else:
        if pair.market != body.market:
            raise ValueError("不能跨市场编辑")
        pref = s.get(StylePreference, (pair.key, uid))
        if pref:
            pref.rule = body.rule
            pref.since = None
    pair.config = cfg
    pair.summary = pair.events = pair.issue = pair.updated = None
    s.flush()
    return pair.key


def preference(s, uid, pair, body):
    pref = s.get(StylePreference, (pair.key, uid), with_for_update=True)
    if not pref:
        pref = StylePreference(key=pair.key, uid=uid, rule=pair.config["rule"])
        s.add(pref)
    if body.favorite is not None:
        pref.favorite = body.favorite
    if body.rule and body.rule != pref.rule:
        pref.rule = body.rule
        pref.since = None
    if body.subscribed is not None:
        pref.since = (pref.since or utc_now()) if body.subscribed else None
    s.commit()


def publish(market, key=None, *, manual=False, private=False, start=None, until=None, progress=None):
    end = target(market)
    db = get_db()
    with db.get_session() as s:
        pairs = repo.jobs(s, market, key)
        requested = universe(p for p in pairs if p.uid is None)
        # Re-publish every dependent view following a shared-leg correction.
        if manual and key and requested:
            pairs = [p for p in repo.jobs(s, market) if requested.intersection(p.config["signals"])]
    errors = [] if private else maintain(market, requested, end, manual, start, until)
    with db.get_session() as s:
        batch = load(s, market, universe(pairs), end)
    cache = {}
    failed = 0
    for i, p in enumerate(pairs):
        if progress:
            progress(i, len(pairs))
        cfg = p.config
        try:
            identity = parameters(cfg)
            if identity not in cache:
                data = materialize(batch, cfg)
                summary, events = {}, {}
                for rule in cfg["rules"]:
                    result = research(data, cfg, rule)
                    summary[rule] = compact(result)
                    events[rule] = result["events"]
                cache[identity] = summary, events
            summary, events = cache[identity]
            with db.session_scope() as s:
                locked = s.get(StylePair, p.key, with_for_update=True)
                if not locked or locked.config != cfg:
                    continue
                latest = summary[cfg["rule"]]
                old = (locked.summary or {}).get(cfg["rule"], {})
                previous = old.get("actual")
                if previous and previous > str(end):
                    continue
                broken = set(errors).intersection(cfg["signals"])
                if latest["actual"] != str(end) or broken:
                    failed += 1
                    locked.issue = "目标日缺数或维护失败 · " + "、".join(
                        f"{l['code']} - {l['name']}（{l['last'] or '无历史'}）"
                        for l in latest["legs"]
                        if l["last"] != str(end) or l["code"] in broken
                    )
                    continue
                else:
                    locked.issue = None
                locked.summary, locked.events, locked.updated = summary, events, utc_now()
            if not manual and not private and previous and previous < str(end) and latest["actual"] == str(end):
                from .alerts import notify

                try:
                    notify(p, events, end)
                except Exception:
                    logger.exception("Style ratio reminders unavailable")
        except Exception:
            logger.exception("Style ratio publication failed")
            failed += 1
            with db.session_scope() as s:
                current = s.get(StylePair, p.key)
                if current and current.config == cfg:
                    current.issue = "计算失败，保留上次结果"
    result = dict(target=str(end), total=len(pairs), failed=failed, failed_symbols=errors)
    if start and until:
        result["coverage"] = coverage_report(batch, requested, start, until)
    return result
