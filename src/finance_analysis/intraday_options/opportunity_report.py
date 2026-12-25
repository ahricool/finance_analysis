"""One closed-minute alert for one symbol, using the triggering observation."""

from datetime import datetime
from zoneinfo import ZoneInfo

from finance_analysis.intraday_options.notification import KIND_LABELS, _clean_text
from finance_analysis.stocks.display import stock_label

BEIJING = ZoneInfo("Asia/Shanghai")
NEW_YORK = ZoneInfo("America/New_York")
DIRECTIONS = {"bullish": "偏多", "bearish": "偏空", "neutral": "震荡", "conflict": "分歧"}
STAGES = {"continuing": "趋势持续", "pullback": "回撤观察", "extended": "短线延伸",
          "conflict": "方向分歧", "waiting": "等待方向"}
STRUCTURES = {"uptrend": "持续走强", "downtrend": "持续走弱", "range": "震荡横盘",
              "breakout_up": "箱体向上突破", "breakout_down": "箱体向下突破",
              "failed_up": "向上突破失败", "failed_down": "向下突破失败",
              "rebound": "下跌后反弹", "pullback": "上涨后回落", "unclear": "结构不明确"}
PHASES = {"waiting": "等待结构", "forming": "待确认", "confirmed": "已确认", "retest": "回踩守住",
          "failed": "已失效", "continuing": "延续中", "pullback": "回撤观察",
          "pausing": "短线停顿", "inside": "区间内", "warming": "结构预热"}


def _score(value):
    return f"{value:.0f}分" if value is not None else "—"


def _price(value):
    return f"{value:.8g}" if value is not None else "—"


def _label(symbol, anchor, names):
    stock = anchor or symbol
    if stock.endswith((".US", ".SH", ".SZ", ".BJ", ".HK")):
        name = stock_label(stock, names.get(stock))
        return _clean_text(f"{symbol}（{name}）" if anchor else name)
    return _clean_text(symbol)


def _window_text(minutes, window):
    arrow = {1: "↑", -1: "↓", 0: "→"}.get(window.get("direction"), "")
    ref = "" if window.get("data_status") == "ready" else "（参考）"
    return f"{minutes}m {arrow}{_score(window.get('score'))}{ref}"


def render_alert(symbol, anchor, names, sample, state):
    label = _label(symbol, anchor, names)
    event = state["last_event"]
    at = datetime.fromisoformat(event["at"])
    title = f"形态提醒 · {label}"
    lines = [
        f"**{label}** · 1分钟收盘",
        f"北京 {at.astimezone(BEIJING):%m-%d %H:%M} · 美东 {at.astimezone(NEW_YORK):%m-%d %H:%M}",
    ]
    structure = sample.get("structure") or {}
    name = STRUCTURES.get(structure.get("kind"), "—")
    if structure.get("oversold") and structure.get("kind") == "rebound":
        name = "超跌反弹"
    ref = "（参考）" if structure.get("reference") else ""
    lines.append(f"当前形态{ref} {name} · {PHASES.get(structure.get('phase'), '—')}")
    context = sample.get("context_24h")
    if context:
        location = context["range_position_pct"]
        volatility = context["realized_volatility_pct"]
        location_text = f"{location:.1f}%" if location is not None else "—"
        volatility_text = f"{volatility:.2f}%" if volatility is not None else "—"
        lines.append(f"近24h（{context['bars']}根）· 区间位置 {location_text} · 已实现波动率 {volatility_text}")
    lines.append("**短线机会**")
    for signal in event["signals"]:
        kind = KIND_LABELS[signal["kind"]]
        stage = "首次延伸" if signal["status"] == "extended" else "首次确认"
        lines.append(f"• {kind} · {DIRECTIONS[signal['direction']]} · {stage} · {_score(signal.get('quality_score'))}")
        lines.append(f"  触发 {_price(signal.get('trigger'))} · 失效 {_price(signal.get('invalidation'))}")

    period = "24h" if sample.get("contract") else "当日"
    change = sample.get("change_pct")
    pct = f"{change:+.2f}%" if change is not None else "—"
    lines.append(f"最新价 {_price(sample.get('price'))} · {period}涨跌幅 {pct}")
    trend = sample.get("summary") or {}
    windows = {w["minutes"]: w for w in sample.get("windows", [])}
    ref = "" if sample.get("trend") else "（参考）"
    lines.append(f"趋势质量{ref} {_score(trend.get('score'))} · {DIRECTIONS.get(trend.get('direction'), '—')} · "
                 f"{STAGES.get(trend.get('state'), '—')}")
    for pair in ((5, 15), (30, 60)):
        lines.append("  |  ".join(_window_text(n, windows.get(n, {})) for n in pair))
    if event.get("exit"):
        lines.append(f"原跟踪结束 · {event['exit']['reason']}")
    position = state.get("position") or {}
    lines.append(f"{event['action']} · {DIRECTIONS.get(position.get('direction'), '暂无跟踪')}")
    lines.append(f"参考价 {_price(position.get('entry'))} · 保护位 {_price(position.get('stop'))}")
    return title, "\n".join(lines)
