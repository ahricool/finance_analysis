"""One deterministic daily transition: prior plan -> open fills -> close decisions."""

from copy import deepcopy
from math import isfinite

import numpy as np

from finance_analysis.stocks.display import stock_label
from finance_analysis.stock_strategies.cn_raw import BREAKOUT, MFE, PARK_ATR, TILT, TILTED, preempt, research_limit
from finance_analysis.stock_strategies.cn_raw_panel import PARK_GROUPS
from finance_analysis.stock_strategies.features import DataNotReady, finite, stop_breached
from finance_analysis.stock_strategies.registry import INITIAL_CAPITAL
from finance_analysis.stock_strategies.signals import decide
from finance_analysis.stock_strategies.us_raw import PARK_SLOTS, budgets
from . import evolution as evo
from . import orthogonal as ortho


def native_scalars(value):
    """Keep NumPy reprs out of SQL parameters and JSON state/payloads."""
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {key: native_scalars(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [native_scalars(item) for item in value]
    return value


def initial_state():
    return dict(
        cash=INITIAL_CAPITAL,
        nav=INITIAL_CAPITAL,
        nav_peak=INITIAL_CAPITAL,
        cycle_peak=INITIAL_CAPITAL,
        max_drawdown=0.0,
        positions={},
        plan=None,
        pause_remaining=0,
        stopped=False,
        sessions=0,
        macro_bad=0,
        breadth_bad=0,
        closed_rounds=0,
        wins=0,
        turnover=0.0,
        turnover_ratio=0.0,
        benchmark_value=1.0,
        benchmark_mark_date=None,
    )


def executable(data, code, side, *, strict=False):
    f = data.features.get(code, {})
    if not finite(f.get("open")) or f["open"] <= 0:
        return False
    if data.market == "CN":
        from finance_analysis.market_review.price_limits import resolve_price_limit_rule

        instrument = data.instruments.get(code, {})
        if strict:
            previous = f.get("previous_close")
            if not finite(previous) or previous <= 0:
                return False
            gap = f["open"] / previous - 1
            return (gap if side == "BUY" else -gap) < research_limit(code, instrument)
        limit = resolve_price_limit_rule(
            code=code,
            name=instrument.get("name", ""),
            pre_close=f.get("previous_close"),
            today=data.day,
            security_type=instrument.get("type", "STOCK").lower(),
        ).limit_ratio
        if limit is not None:
            previous = f.get("previous_close")
            if not finite(previous) or previous <= 0:
                return False
            gap = f["open"] / previous - 1
            if (side == "BUY" and gap >= limit - 0.001) or (side == "SELL" and gap <= -limit + 0.001):
                return False
    return True


def rebase(position, data, code):
    anchor = data.prices.get(code, {}).get(position["mark_date"])
    if not finite(anchor) or anchor <= 0:
        raise DataNotReady(f"缺少{code}持仓估值锚点{position['mark_date']}，无法核对复权尺度")
    scale = anchor / position["mark"]
    if abs(scale - 1) < 1e-9:
        return None
    old = position["quantity"]
    position["quantity"] /= scale
    for key in ("mark", "entry_price", "peak", "stop"):
        if position.get(key) is not None:
            position[key] *= scale
    return dict(
        code=code,
        name=position.get("name"),
        scale=scale,
        quantity_before=old,
        quantity_after=position["quantity"],
        reason="前复权尺度桥接，保持此前持仓价值与成本不变",
    )


def _open_buys(plan, positions, traded, data, free, blocked, *, strict):
    # Resolve the executable prefix using only the frozen plan and open, before sizing.
    selected = []
    held = set(positions)
    seen = held | traded
    park_groups = {PARK_GROUPS[c] for c, pos in positions.items() if data.market == "CN" and pos.get("leg") == "park"}
    for candidate in plan["candidates"]:
        if len(selected) >= free:
            break
        code = candidate["code"]
        if code in seen or plan["exits"].get(code):
            continue
        if held.intersection(candidate.get("conflicts", ())):
            continue
        group = PARK_GROUPS[code] if data.market == "CN" and candidate.get("leg") == "park" else None
        if group in park_groups:
            blocked.append(dict(code=code, name=candidate["name"], action="BUY", reason="同风险组防御ETF仍占用仓位"))
            continue
        if candidate.get("blocked_at_signal") or not executable(data, code, "BUY", strict=strict):
            blocked.append(
                dict(code=code, name=candidate["name"], action="BUY", reason="买入开盘不可交易；本次候选不成交")
            )
            continue
        if group is not None:
            park_groups.add(group)
        selected.append(candidate)
        held.add(code)
        seen.add(code)
    return selected


def _atr_multiple(spec, item):
    if spec.family == ortho.MB and "entry_price" in item:
        mfe = item["peak"] / item["entry_price"] - 1
        return spec.atr * min([1.] + [mult for level, mult in ortho.MFE if mfe >= level])
    if spec.family == evo.AA and item["leg"] != "stock":
        return PARK_ATR
    if spec.family in MFE and item.get("leg") == "stock" and "entry_price" in item:
        mfe = item["peak"] / item["entry_price"] - 1
        return min([spec.atr] + [m for threshold, m in MFE[spec.family] if mfe >= threshold])
    return PARK_ATR if spec.raw_db and item.get("leg") == "park" else spec.atr


def advance(spec, previous, data, start_date):
    us = spec.raw_db and data.market == "US"
    strict = spec.family in BREAKOUT or (spec.family == "allmarket" and spec.version == "2")
    strict = strict or spec.family in ortho.WEIGHTS
    evolved = spec.family in evo.US or spec.family in ortho.US
    audited = (
        evolved or spec.family in ortho.WEIGHTS
        or spec.family in (evo.AA, "dual20_tilt", "all20_bonus")
        or (spec.family == "allmarket" and spec.version == "2")
    )
    rate = evo.COST if audited else 0
    state = deepcopy(previous)
    positions = state["positions"]
    fills, adjustments, blocked, warnings = [], [], [], []
    old_nav = state["nav"]
    for code, pos in positions.items():
        change = rebase(pos, data, code)
        if change:
            adjustments.append(change)
    plan = state["plan"]
    if plan and plan["execution_date"] != data.day.isoformat():
        raise ValueError("待执行计划日期与下一结算交易日不一致")
    if not plan and state["sessions"]:
        raise ValueError("连续账本缺少上一交易日计划")
    # Risk pause counts exchange opens, including the first attempted liquidation.
    paused = state["pause_remaining"] > 0
    if paused:
        state["pause_remaining"] -= 1
    if state["stopped"] and not paused and not positions and spec.risk_engine in {"20261021", "20261023"}:
        state["stopped"] = False
        state["cycle_peak"] = state["cash"]
    traded = set()
    if plan:
        for code, pos in list(positions.items()):
            reasons = list(dict.fromkeys([*pos.get("pending_exit", []), *plan["exits"].get(code, [])]))
            if not reasons:
                continue
            if not executable(data, code, "SELL", strict=strict):
                pos["pending_exit"] = reasons
                if spec.family in ortho.IDS:
                    pos.setdefault("pending_signal", plan["signal_date"])
                blocked.append(
                    dict(code=code, name=pos["name"], action="SELL", reason="卖出开盘不可交易，保留待卖出状态")
                )
                continue
            price, quantity = data.features[code]["open"], pos["quantity"]
            pnl = quantity * (price - pos["entry_price"]) - quantity * (price + pos["entry_price"]) * rate
            state["cash"] += quantity * price - quantity * price * rate
            state["turnover"] += quantity * price
            state["closed_rounds"] += 1
            state["wins"] += int(pnl > 0)
            fills.append(
                dict(
                    code=code,
                    name=pos["name"],
                    action="SELL",
                    **({"leg": pos["leg"], "opened_date": pos["opened_date"]} if spec.raw_db else {}),
                    quantity=quantity,
                    price=price,
                    amount=quantity * price,
                    fee=quantity * price * rate,
                    pnl=pnl,
                    reasons=reasons,
                    signal_date=pos.get("pending_signal", plan["signal_date"]),
                )
            )
            del positions[code]
            traded.add(code)
        held_value = sum(
            p["quantity"]
            * (
                data.features[c]["open"]
                if finite(data.features.get(c, {}).get("open")) and data.features[c]["open"] > 0
                else p["mark"]
            )
            for c, p in positions.items()
        )
        opening = state["cash"] + held_value
        if evolved and state["stopped"] and not positions:
            state.update(stopped=False, pause_remaining=spec.cooldown - 1, cycle_peak=state["cash"])
            paused = True
        can_buy = not paused
        if state["stopped"]:
            # October 23 research resumes only when already flat at the open.
            # A delayed liquidation after cooldown must wait until the next open.
            can_buy = can_buy and not positions and spec.risk_engine != "20261023"
        free = spec.slots - len(positions)
        if us:
            parking = plan["market"]["park_on"]
            stocks = sum(p["leg"] == "stock" for p in positions.values())
            if parking:
                can_buy = not stocks and state["cash"] > 0.15 * opening
                if evolved:
                    can_buy = can_buy and not paused and not state["stopped"]
                free = (1 if evolved else PARK_SLOTS) - len(positions)
            else:
                can_buy = not paused and len(positions) == stocks and (not state["stopped"] or not stocks)
        if can_buy:
            available = state["cash"]
            selected = _open_buys(plan, positions, traded, data, free, blocked, strict=strict)
            if evolved:
                amounts = evo.budgets(spec, selected, free, available, opening, held=held_value)
            elif us:
                amounts = budgets(spec, selected, free, available, opening)
            tilt = (
                spec.family in (*TILTED, evo.AA, *ortho.WEIGHTS)
                and free == len(selected) == 2
                and all(item["leg"] == "stock" for item in selected)
            )
            for index, candidate in enumerate(selected):
                code = candidate["code"]
                price = data.features[code]["open"]
                # Signal ATR lives in yesterday's price scale; anchor at yesterday's close.
                signal_close = data.prices.get(code, {}).get(plan["signal_date"])
                if not finite(signal_close) or signal_close <= 0:
                    raise DataNotReady(f"缺少{code}信号日复权锚点")
                scale = signal_close / candidate["signal_close"]
                atr = candidate["atr"] * scale
                if us:
                    budget = min(state["cash"], amounts[index])
                elif spec.family in ortho.WEIGHTS and tilt:
                    budget = min(state["cash"], available * ortho.WEIGHTS[spec.family][index])
                elif spec.family == evo.AA and tilt:
                    budget = available * (evo.CN_TILT if index == 0 else 1 - evo.CN_TILT)
                elif spec.family in TILTED:
                    weight = (TILT if index == 0 else 1 - TILT) if tilt else 1 / free
                    budget = min(state["cash"], available * weight)
                else:
                    budget = min(state["cash"], opening / spec.slots)
                role = dict(leg=candidate["leg"], opened_date=data.day.isoformat()) if spec.raw_db else {}
                if budget <= 0.000001:
                    continue
                if state["stopped"] and not (us and parking):
                    state["cycle_peak"] = opening
                    state["stopped"] = False
                quantity = budget / (price * (1 + rate)) if us else budget / (1 + rate) / price
                if audited and not us:
                    if code.startswith("688") or code.endswith(".BJ"):
                        quantity = int(quantity) if quantity >= (200 if code.startswith("688") else 100) else 0
                    else:
                        quantity = int(quantity // 100) * 100
                    if not quantity:
                        blocked.append(dict(code=code, name=candidate["name"], action="BUY", reason="不足最小买入数量"))
                        continue
                budget = quantity * price
                positions[code] = dict(
                    quantity=quantity,
                    entry_price=price,
                    name=candidate["name"],
                    mark=price,
                    mark_date=data.day.isoformat(),
                    peak=price,
                    stop=(price - _atr_multiple(spec, candidate) * atr
                          if spec.atr and spec.family not in ortho.US else None),
                    **role,
                    pending_exit=[],
                )
                state["cash"] -= budget + budget * rate
                state["turnover"] += budget
                traded.add(code)
                fills.append(
                    dict(
                        code=code,
                        name=candidate["name"],
                        action="BUY",
                        quantity=quantity,
                        price=price,
                        amount=budget,
                        fee=budget * rate,
                        **(
                            dict(
                                entry_score=candidate["score"],
                                factor_bucket=spec.family if candidate["leg"] == "stock" else candidate["leg"],
                            )
                            if audited
                            else {}
                        ),
                        pnl=None,
                        **role,
                        reasons=(
                            [f"{candidate['score_label']} 排名入场"] if spec.raw_db else ["上一交易日收盘候选入场"]
                        ),
                        signal_date=plan["signal_date"],
                    )
                )
    # A suspended/missing close is valued at its last observed mark and explicitly disclosed.
    stale = []
    for code, pos in positions.items():
        f = data.features.get(code, {})
        if f.get("valid"):
            pos["mark"], pos["mark_date"] = f["close"], data.day.isoformat()
        else:
            stale.append(code)
    nav = state["cash"] + sum(p["quantity"] * p["mark"] for p in positions.values())
    if not isfinite(nav) or nav <= 0 or state["cash"] < -0.000001:
        raise ValueError("模拟账户净值或现金守恒校验失败")
    state["nav"] = nav
    state["turnover_ratio"] += sum(f["amount"] for f in fills) / nav
    if spec.risk_engine in ("20261222", "20261226"):
        for p in positions.values():
            p["held_sessions"] = p.get("held_sessions", 0) + 1
    liquidate = []
    if not state["stopped"]:
        state["cycle_peak"] = max(state["cycle_peak"], nav)
        threshold = state["cycle_peak"] * (1 - spec.account_dd)
        triggered = nav <= threshold if us or spec.risk_engine == "20261020" else nav < threshold
        exposed = [c for c, p in positions.items() if evolved or not us or p.get("leg") == "stock"]
        if spec.account_dd and exposed and triggered:
            state["stopped"], state["pause_remaining"] = True, spec.cooldown
            liquidate = exposed
    decision = decide(spec, state, data)
    # The audited VT window ends one session before the decision close.
    if evolved and state["sessions"]:
        state["returns20"] = (state.get("returns20", []) + [nav / old_nav - 1])[-20:]
    for code in liquidate:
        reasons = decision["exits"].setdefault(code, [])
        if spec.family in ortho.US:
            reasons.insert(0, "账户回撤触发清仓与暂停")
        else:
            reasons.append("账户回撤触发清仓与暂停")
    # Compare with the existing stop before incorporating this close's peak/ATR.
    for code, pos in positions.items():
        f = data.features.get(code, {})
        reasons = decision["exits"].setdefault(code, [])
        if stop_breached(pos, f):
            if spec.family == ortho.MB and not pos.get("pending_exit"):
                reasons.clear()
            if not (spec.family == ortho.MB and pos.get("pending_exit")):
                reasons.append("收盘跌破此前ATR跟踪线")
        if f.get("valid"):
            pos["peak"] = max(pos["peak"], f["close"])
            if spec.atr and spec.family not in ortho.US and finite(f.get("atr")):
                pos["stop"] = max(pos["stop"], pos["peak"] - _atr_multiple(spec, pos) * f["atr"])
    state["macro_bad"], state["breadth_bad"] = decision["macro_bad"], decision["breadth_bad"]
    for item in decision["candidates"]:
        item["signal_close"] = data.features[item["code"]]["close"]
    exits = {
        c: list(dict.fromkeys([*positions[c].get("pending_exit", []), *decision["exits"].get(c, [])]))
        for c in positions
    }
    candidates = [r for r in decision["candidates"] if not decision["exits"].get(r["code"])]
    if spec.family in ("dual20", "dual_s3", *BREAKOUT):
        preempt(positions, exits, candidates, spec.slots)
    state["plan"] = dict(
        **({"market": decision["market"]} if spec.raw_db else {}),
        signal_date=data.day.isoformat(),
        execution_date=data.next_day.isoformat(),
        candidates=candidates,
        exits=exits,
        status="PAUSED" if state["pause_remaining"] or (state["stopped"] and positions) else "READY",
    )
    state["nav_peak"] = max(state["nav_peak"], nav)
    drawdown = nav / state["nav_peak"] - 1
    state["max_drawdown"] = min(state["max_drawdown"], drawdown)
    state["sessions"] += 1
    benchmark = data.features.get(data.benchmark, {})
    if not benchmark.get("valid"):
        raise DataNotReady("等待当日基准有效收盘")
    if state["benchmark_mark_date"]:
        anchor = data.prices.get(data.benchmark, {}).get(state["benchmark_mark_date"])
        if not finite(anchor) or anchor <= 0:
            raise DataNotReady("缺少基准复权估值锚点")
        state["benchmark_value"] *= benchmark["close"] / anchor
    state["benchmark_mark_date"] = data.day.isoformat()
    years = ((data.day - start_date).days + 1) / 365.25
    cagr = float((nav / INITIAL_CAPITAL) ** (1 / years) - 1) if state["sessions"] >= 20 else None
    if cagr is not None and not isfinite(cagr):
        cagr = None
    if stale:
        warnings.append(
            "以下持仓缺少有效收盘，暂用最后估值：" + ", ".join(stock_label(c, positions[c].get("name")) for c in stale)
        )
    payload = dict(
        cash=state["cash"],
        positions=positions,
        fills=fills,
        adjustments=adjustments,
        blocked=blocked,
        plan=state["plan"],
        warnings=warnings,
        stale_codes=stale,
        sessions=state["sessions"],
        closed_rounds=state["closed_rounds"],
        win_rate=state["wins"] / state["closed_rounds"] if state["closed_rounds"] else None,
        annual_turnover=state["turnover_ratio"] / years,
        pause_remaining=state["pause_remaining"],
        breadth=decision["breadth"],
        breadth_denominator=decision["breadth_denominator"],
        provenance=(dict(data.provenance, formula="2026-12-26-orthogonal-high-cagr")
                    if spec.family in ortho.IDS else data.provenance),
        next_is_historical=False,
    )
    snapshot = dict(
        nav=nav,
        daily_return=nav / old_nav - 1,
        total_return=nav / INITIAL_CAPITAL - 1,
        cagr=cagr,
        drawdown=drawdown,
        max_drawdown=state["max_drawdown"],
        exposure=(nav - state["cash"]) / nav,
        benchmark_return=state["benchmark_value"] - 1,
        payload=deepcopy(payload),
    )
    return native_scalars(state), native_scalars(snapshot)


def settlement_alert(spec, market, day, snapshot):
    currency = "CNY" if market == "CN" else "USD"
    payload = snapshot["payload"]
    title = f"{market} 策略模拟 · {spec.name} · {day} 成交"
    lines = ["历史补算" if payload.get("replayed") else "盘后结算"]
    for f in payload["fills"]:
        side = "开仓" if f["action"] == "BUY" else "平仓"
        lines.append(
            f"{side} {stock_label(f['code'], f.get('name'))} · {f['quantity']:.4f} 股 × {f['price']:.4f} {currency}"
            f" · 成交额 {f['amount']:.2f} · 信号日 {f['signal_date']} · {'、'.join(f['reasons'])}"
        )
        if f["pnl"] is not None:
            lines.append(f"本笔已实现盈亏 {f['pnl']:+.2f} {currency}")
    lines.extend(
        [
            f"账户权益 {snapshot['nav']:.2f} {currency} · 现金 {payload['cash']:.2f} {currency}",
            f"累计总收益 {snapshot['nav'] - INITIAL_CAPITAL:+.2f} {currency}（{snapshot['total_return']:+.2%}）",
            "当前持仓",
        ]
    )
    for code, p in payload["positions"].items():
        lines.append(
            f"{stock_label(code, p.get('name'))} · {p['quantity']:.4f} 股 · 成本 {p['entry_price']:.4f} "
            f"· 估值 {p['mark']:.4f}（{p['mark_date']}）"
        )
    if not payload["positions"]:
        lines.append("空仓")
    return title, lines
