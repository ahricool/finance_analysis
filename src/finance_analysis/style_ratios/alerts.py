"""User-only, opt-in research messages. No channel dispatch."""

import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from finance_analysis.database.models.style_ratios import StyleNotice, StylePreference
from finance_analysis.database.session import get_db
from finance_analysis.market_review.trading_calendar import get_market_session_close
from finance_analysis.notification.categories import MessageType
from finance_analysis.notification.service import get_notification_service

from .catalog import NAMES, STYLE_NAMES, VERSION


def notify(pair, events, end):
    close = get_market_session_close(pair.market.lower(), end)
    db = get_db()
    with db.get_session() as s:
        prefs = s.scalars(
            select(StylePreference).where(StylePreference.key == pair.key, StylePreference.since <= close)
        ).all()
    for pref in prefs:
        latest = events.get(pref.rule, [])
        if not latest or latest[-1]["day"] != str(end) or pair.uid not in (None, pref.uid):
            continue
        e = latest[-1]
        try:
            with db.session_scope() as s:
                claim = s.execute(
                    insert(StyleNotice)
                    .values(key=pair.key, uid=pref.uid, day=end, version=f"{VERSION}/{pref.rule}", action=e["action"])
                    .on_conflict_do_nothing()
                )
                if not claim.rowcount:
                    continue
                current = s.get(StylePreference, (pair.key, pref.uid), with_for_update=True)
                if current is None or current.rule != pref.rule or current.since != pref.since:
                    s.rollback()
                    continue
                url = f"/market/style-ratios?market={pair.market}&pair={pair.key}&rule={pref.rule}"
                identities = [
                    f"{c} - {pair.config.get('names', {}).get(c) or NAMES.get(c) or '名称暂缺'}"
                    for c in pair.config["signals"]
                ]
                legs = " / ".join(identities)
                a, b = (STYLE_NAMES.get(c) or label for c, label in zip(pair.config["signals"], identities))
                actions = {
                    "A": f"转入{a}",
                    "B": f"转入{b}",
                    "start": f"开始定投{a}",
                    "stop": "停投",
                    "half": f"减半{a}",
                }
                text = (
                    f"{legs}\n"
                    f"{end} 归一化比值 {e['ratio']:.6f}，上下轨 {e['upper']:.6f} / {e['lower']:.6f}。"
                    f"{e['reason']}，下一交易日模拟{actions[e['action']]}。\n[查看风格比值]({url})"
                )
                if (
                    get_notification_service().persist(
                        text,
                        session=s,
                        uid=pref.uid,
                        title=f"风格比值 · {pair.config['name']}",
                        message_type=MessageType.RESEARCH,
                    )
                    is None
                ):
                    raise RuntimeError("Failed to persist user notice")
        except Exception:
            logging.getLogger(__name__).exception("Style ratio inbox unavailable")
