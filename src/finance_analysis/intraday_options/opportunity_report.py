"""Readable, shared 15-minute reports using the same data as the market tables."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from finance_analysis.intraday_options.notification import KIND_LABELS, _clean_text
from finance_analysis.stocks.display import stock_label

PERIOD = timedelta(minutes=15)
BEIJING = ZoneInfo("Asia/Shanghai")
NEW_YORK = ZoneInfo("America/New_York")
DIRECTIONS = {"bullish": "偏多", "bearish": "偏空", "neutral": "震荡", "conflict": "分歧",
              1: "偏多", -1: "偏空", 0: "震荡"}
STAGES = {"continuing": "趋势持续", "pullback": "回撤观察", "extended": "短线延伸",
          "conflict": "方向分歧", "waiting": "等待方向"}
STRUCTURES = {"uptrend": "持续走强", "downtrend": "持续走弱", "range": "震荡横盘",
              "breakout_up": "箱体向上突破", "breakout_down": "箱体向下突破",
              "failed_up": "向上突破失败", "failed_down": "向下突破失败",
              "rebound": "下跌后反弹", "pullback": "上涨后回落", "unclear": "结构不明确"}
PHASES = {"waiting": "等待结构", "forming": "待确认", "confirmed": "已确认", "retest": "回踩守住",
          "failed": "已失效", "continuing": "延续中", "pullback": "回撤观察",
          "pausing": "短线停顿", "inside": "区间内", "warming": "结构预热"}
DATA_STATUS = {"waiting": "等待采集", "warming": "窗口不足", "gap": "分钟缺失",
               "delayed": "分钟行情延迟", "invalid_time": "时间异常"}
QUOTE_STATUS = {"missing": "暂无报价", "delayed": "报价延迟", "invalid_time": "报价时间异常"}


def digest_title(boundary):
    return f"短线机会提醒 · {boundary.astimezone(BEIJING):%Y-%m-%d %H:%M}"


def _instant(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, UTC)
    return datetime.fromisoformat(value) if isinstance(value, str) else value


def _clock(value, zone=BEIJING):
    at = _instant(value)
    return at.astimezone(zone).strftime("%m-%d %H:%M") if at else "—"


def _number(value, digits=0):
    return f"{value:.{digits}f}" if value is not None else "—"


def _price(value):
    return f"{value:.8g}" if value is not None else "—"


def _pct(value):
    return f"{value:+.2f}%" if value is not None else "—"


def _direction(value):
    return DIRECTIONS.get(value, "—")


def _label(row, names):
    symbol = row["symbol"]
    anchor = row.get("underlying_symbol")
    stock = anchor or symbol
    if stock.endswith((".US", ".SH", ".SZ", ".BJ", ".HK")):
        name = stock_label(stock, names.get(stock))
        return _clean_text(f"{symbol}（{name}）" if anchor else name)
    return _clean_text(symbol)


def _analysis(row):
    return (row.get("analysis") if row["source"] == "contract" else row.get("result")) or {}


def _windows(row):
    windows = _analysis(row).get("windows") or {}
    if row["source"] != "contract":
        return {w["minutes"]: w for w in windows}
    return {
        int(n): {
            "score": w.get("score"), "direction": w.get("direction"),
            "return_pct": w.get("returnPct"), "data_status": w.get("dataStatus"),
            "missing_bars": w.get("missingBars"), "available_bars": w.get("availableBars"),
        }
        for n, w in windows.items()
    }


def _window_text(window):
    if window.get("score") is None:
        count = window.get("available_bars")
        return f"—（{count}根）" if count is not None else "—"
    arrow = {1: "↑", -1: "↓", 0: "→"}.get(window.get("direction"), "·")
    ref = f"（缺{window.get('missing_bars') or '部分'}根）" if window.get("data_status") != "ready" else ""
    return f"{arrow}{_number(window['score'])}分 {_pct(window.get('return_pct'))}{ref}"


def _fresh_at_boundary(row, boundary):
    return _instant(_analysis(row).get("as_of")) == boundary


def _summary(rows, boundary, names):
    counts = Counter()
    moves = []
    for row in rows:
        window = _windows(row).get(15, {})
        direction = _direction(window.get("direction"))
        if (_fresh_at_boundary(row, boundary) and window.get("data_status") == "ready"
                and window.get("score") is not None and direction != "—"):
            counts[direction] += 1
            if window.get("return_pct") is not None:
                moves.append((window["return_pct"], _label(row, names)))
        else:
            counts["数据不足/延迟"] += 1
    labels = ("偏多", "偏空", "震荡", "数据不足/延迟")
    lines = ["  ·  ".join(f"{label} {counts[label]}" for label in labels if counts[label])]
    if moves:
        strongest, weakest = max(moves), min(moves)
        if strongest[0] > 0:
            lines.append(f"最强 {strongest[1]} {_pct(strongest[0])}")
        if weakest[0] < 0:
            lines.append(f"最弱 {weakest[1]} {_pct(weakest[0])}")
    return lines


def _opportunity(row, boundary):
    analysis = _analysis(row)
    if row["source"] == "contract":
        branch = analysis.get("opportunity")
        now = _instant(row.get("observed_at")) or boundary
        expiry = _instant(branch.get("expires_at")) if branch else None
        if not row.get("quote") or not _fresh_at_boundary(row, boundary):
            return None, "行情延迟/暂无报价"
        if not branch or (expiry and expiry <= now):
            return None, "数据不足" if _windows(row).get(15, {}).get("data_status") != "ready" else "暂无确认"
    else:
        eligible = row.get("opportunity_eligible") and _fresh_at_boundary(row, boundary)
        branch = row.get("ranked_opportunity") if eligible else None
        if not branch:
            opportunities = analysis.get("opportunities") or {}
            reference = opportunities.get("primary") or next(iter(opportunities.get("branches") or []), None)
            if reference:
                kind = KIND_LABELS.get(reference["kind"], reference["kind"])
                stage = {"forming": "形成中", "confirmed": "参考确认", "extended": "已延伸",
                         "invalidated": "已失效", "expired": "已过期"}.get(reference["status"], "观察")
                return None, f"{kind} · {_direction(reference.get('direction'))} · {stage}"
            return None, "数据不足" if opportunities.get("reference", True) else "等待机会"
    return branch, (f"{KIND_LABELS.get(branch['kind'], branch['kind'])} · {_direction(branch['direction'])} "
                    f"{_number(branch['quality_score'])}分")


def _tracking_lines(state, boundary):
    position = state.get("position")
    event = state.get("last_event") or {}
    lines = []
    as_of = _instant(state.get("as_of"))
    if as_of and as_of > boundary:
        return []
    if position:
        ref = f"（截至 {_clock(as_of)}）" if as_of and as_of < boundary else ""
        lines.append(f"跟踪{ref} {_direction(position['direction'])} · "
                     f"参考 {_price(position['entry'])} / 保护 {_price(position['stop'])}")
    elif exit_event := state.get("last_exit"):
        exit_at = _instant(exit_event.get("at"))
        if exit_at and exit_at <= boundary - PERIOD:
            lines.append(f"跟踪已结束 · {exit_event['reason']} · {_clock(exit_at)}")
    at = _instant(event.get("at"))
    if at and boundary - PERIOD < at <= boundary:
        exit_event = event.get("exit")
        signals = event.get("signals") or []
        parts = [event.get("action")] if event.get("action") else []
        if exit_event:
            parts.append(f"{_direction(exit_event['direction'])}失效：{exit_event['reason']}")
        if signals:
            parts.append("、".join(dict.fromkeys(KIND_LABELS.get(s["kind"], s["kind"]) for s in signals)))
        if parts:
            lines.append(f"近15m 跟踪变化 · {' / '.join(parts)}")
    return lines


def _metric(row, key, boundary):
    reading = (row.get("list_metrics") or {}).get(key) or {}
    value = reading.get("value")
    if value is None:
        return "—"
    if key == "account_ratio":
        result = f"{value:.2f}倍"
    elif key == "buy_share":
        result = f"{value * 100:.2f}%"
    else:
        result = _pct(value * 100)
    coverage = reading.get("available_minutes")
    if coverage and key in {"price_change", "oi_change"}:
        result += f"（{coverage}/60参考）"
    at = _instant(reading.get("timestamp"))
    if at and boundary - at > timedelta(minutes=6):
        result += "（延迟）"
    return result


def _contract_lines(row, analysis, boundary):
    trend = analysis.get("trend_1m") or {}
    trend_label = {"above": "多", "below": "空", "neutral": "中"}.get(trend.get("state"))
    streak = f"{trend_label}{trend['streak']}" if trend_label and trend.get("streak") else "—"
    pattern = analysis.get("pattern_1m") or {}
    signal = pattern.get("signal") if pattern.get("status") == "active" else None
    pattern_label = _clean_text(signal["pattern_name"]) if signal else "—"
    if signal and signal.get("stage"):
        stages = {"forming": "形成中", "warning": "观察", "confirmed": "已确认"}
        pattern_label += " · " + stages.get(signal["stage"], "观察")
    return [
        f"趋势持续 {streak} · 最近形态 {pattern_label}",
        f"1h 涨跌 {_metric(row, 'price_change', boundary)} · OI {_metric(row, 'oi_change', boundary)}",
        f"1h 主动买入 {_metric(row, 'buy_share', boundary)} · "
        f"账户多空比 {_metric(row, 'account_ratio', boundary)}",
    ]


def _row_lines(row, boundary, names, tracking):
    analysis = _analysis(row)
    is_contract = row["source"] == "contract"
    if is_contract:
        quote = row.get("quote") or {}
        price, change = quote.get("price"), quote.get("change_pct")
        quote_label = "24h"
        quote_note = "" if quote else " · 暂无报价"
    else:
        price, change = row.get("last_price"), row.get("change_pct")
        quote_label = "当日"
        note = QUOTE_STATUS.get(row.get("quote_status"))
        quote_note = f" · {note}" if note else ""
        if note and row.get("quote_time"):
            quote_note += f"（{_clock(row['quote_time'])}）"

    categories = {"COIN": "加密货币", "EQUITY": "股票/ETF", "KR_EQUITY": "韩股", "COMMODITY": "商品"}
    category = categories.get(row.get("category"))
    heading = f"**{_label(row, names)}**" + (f" · {category}" if category else "")
    lines = [heading, f"价格 {_price(price)} · {quote_label} {_pct(change)}{quote_note}"]
    if not analysis:
        lines.append("暂无分钟行情")
    else:
        fresh = _fresh_at_boundary(row, boundary)
        windows = _windows(row)
        complete = len(windows) == 4 and all(w.get("data_status") == "ready" for w in windows.values())
        ref = "" if fresh and complete else "（参考）"
        branch, opportunity = _opportunity(row, boundary)
        direction = (branch or analysis).get("direction")
        lines.append(f"趋势{ref} {_number(analysis.get('score'))}分 · "
                     f"{_direction(direction)} · {STAGES.get(analysis.get('state'), '—')}")
        if not fresh:
            lines.append(f"分钟行情截至 {_clock(analysis.get('as_of'))}（参考）")
        elif not is_contract and row.get("data_status") in DATA_STATUS:
            lines.append(DATA_STATUS[row["data_status"]])
        lines.append("5m " + _window_text(windows.get(5, {})) + "  |  15m " + _window_text(windows.get(15, {})))
        lines.append("30m " + _window_text(windows.get(30, {})) + "  |  60m " + _window_text(windows.get(60, {})))
        structure = analysis.get("structure") or {}
        if structure:
            name = STRUCTURES.get(structure.get("kind"), "—")
            if structure.get("oversold") and structure["kind"] == "rebound":
                name = "超跌反弹"
            details = [name, PHASES.get(structure.get("phase"), "—")]
            if structure.get("background"):
                details.append(f"{_direction(structure['background'])}背景")
            if structure.get("reference"):
                missing = structure.get("missing_bars")
                details.append(f"参考·缺{missing}根" if missing is not None else "参考")
            lines.append("结构 " + " · ".join(details))
        lines.append(f"机会 {opportunity}")
        if branch:
            lines.append(f"触发 {_price(branch.get('trigger'))} · 失效 {_price(branch.get('invalidation'))}")
    if is_contract:
        lines.extend(_contract_lines(row, analysis, boundary))
    lines.extend(_tracking_lines(tracking.get(row["symbol"], {}), boundary))
    return lines


def _detail_sort_key(row):
    score = _analysis(row).get("score") if row["source"] == "contract" else None
    return score is None, -(score or 0), row["symbol"]


def render_digest(boundary, rows, names, tracking):
    start = boundary - PERIOD
    lines = [
        "📊 **短线机会 · 15分钟汇总**",
        f"{_clock(start)}–{boundary.astimezone(BEIJING):%H:%M} 北京",
        f"{_clock(start, NEW_YORK)}–{boundary.astimezone(NEW_YORK):%H:%M} 美东",
        "",
        f"**近15分钟趋势** · {len(rows)} 个标的",
        *_summary(rows, boundary, names),
    ]
    for source, heading in (("contract", "合约行情"), ("options", "日内期权交易"), ("stock", "其他证券")):
        group = sorted((row for row in rows if row["source"] == source), key=_detail_sort_key)
        if group:
            lines.extend(["", f"**{heading} · {len(group)}**"])
            for row in group:
                lines.extend(["", *_row_lines(row, boundary, names, tracking)])
    return "\n".join(lines)
