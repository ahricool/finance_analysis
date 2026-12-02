"""Render an entire symbol transition, including concurrent shapes and any prior exit."""
from finance_analysis.intraday_options.notification import KIND_LABELS
from finance_analysis.stocks.display import stock_label

DIRECTIONS = {"bullish": "偏多", "bearish": "偏空"}


def render(symbol, anchor, names, state, event):
    stock = anchor or symbol
    label = symbol
    if stock.endswith((".US", ".SH", ".SZ", ".BJ", ".HK")):
        identity = stock_label(stock, names.get(stock))
        label = f"{symbol}（{identity}）" if anchor else identity
    position = state["position"]
    exit_event = event["exit"]
    actions = []
    lines = []
    if exit_event:
        actions.append(DIRECTIONS[exit_event["direction"]] + "失效")
        lines.append(f"结束跟踪：{exit_event['reason']} · {exit_event['at']}")
        lines.append(f"原跟踪参考价 {exit_event['entry']:.8g} · 开始于 {exit_event['opened_at']}")
        if "stop" in exit_event:
            lines.append(f"触及保护位 {exit_event['stop']:.8g}")
    if event["action"]:
        direction = DIRECTIONS[position["direction"]] if position else ""
        actions.append(" ".join(filter(None, [event["action"], direction])))
    signals = event["signals"]
    if signals:
        actions.append(KIND_LABELS[signals[0]["kind"]] + (f"等{len(signals)}个形态" if len(signals) > 1 else ""))
    for signal in signals:
        stage = "首次延伸" if signal["status"] == "extended" else "确认"
        evidence = signal["breakout_alert_score"]
        qualification = signal.get("breakout_alert_reason")
        lines.append(f"{KIND_LABELS[signal['kind']]} · {DIRECTIONS[signal['direction']]} · {stage}"
                     f" · 质量 {signal['quality_score']:.0f}分 · 触发位 {signal['trigger']:.8g} · 形态失效位 {signal['invalidation']:.8g}"
                     + (f" · {qualification or '突破证据'} {evidence:.1f}分" if evidence is not None else ""))
        if context := signal.get("breakout_alert_context"):
            lines.append(f"收盘越过小时边界 {context['hour_edge']:.8g} 达 {context['distance_atr']:.2f} ATR，"
                         f"突破段均量为基准的 {context['volume_ratio']:.1f} 倍")
        lines.append(f"形态有效至 {signal['expires_at']}")
    if position:
        lines.append(f"提醒参考价 {position['entry']:.8g} · 当前保护位 {position['stop']:.8g}")
    lines.append(f"闭合分钟 {event['at']} · 收盘 {event['price']:.8g}")
    title = f"{label} 短线机会 · {' / '.join(actions)}"
    return title[:300], "\n".join([title, *lines])
