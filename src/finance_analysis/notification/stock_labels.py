"""Present stock identities in saved messages without modifying the archived Markdown."""

import logging
import re

from finance_analysis.stocks.display import stock_label

logger = logging.getLogger(__name__)

# Leave URLs, paths, code spans and fenced evidence intact. A symbol has a market
# suffix and must be a standalone token, never a fragment of a field or an ID.
_TOKENS = re.compile(
    r"```[\s\S]*?(?:```|\Z)|`[^`\n]*`|(?:https?://|(?<!\S)/)\S+|\]\([^)]*\)"
    r"|(?<![A-Za-z0-9_./:-])(?P<code>[A-Z0-9]+(?:[.-][A-Z0-9]+)*\.(?:US|SH|SZ|BJ|HK))"
    r"(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])"
)


# The old calendar formatter stripped .US and prefixed earnings rows with the
# native US ticker. Limit reconstruction to that exact legacy calendar layout.
_LEGACY_EARNINGS = re.compile(r"(?m)^- ([A-Z][A-Z0-9.-]*) 财报：")


def normalize_calendar_message(text):
    if not text.startswith("【财经日历】时间调整"):
        return text
    return _LEGACY_EARNINGS.sub(lambda m: f"- {m[1].removesuffix('.US')}.US 财报：", text)


def _unpaired(text):
    for match in _TOKENS.finditer(text):
        code = match["code"]
        if not code:
            continue
        if text.startswith(" - ", match.end()):
            continue
        yield match


def message_codes(text):
    return {match["code"] for match in _unpaired(text)}


def label_message(text, names):
    parts = []
    start = 0
    for match in _unpaired(text):
        code = match["code"]
        if code not in names:
            continue
        before = text[:match.start()].rstrip()
        after = text[match.end():].lstrip()
        name = names[code]
        if name and (
            before.endswith((name, name + " ·", name + "（", name + "("))
            or after.startswith((name, f"（{name}）", f"({name})"))
        ):
            continue
        # Old simulated fill headers include the captured name, which can differ
        # from today's master data. Preserve that historical label.
        if before.endswith(("· 做多", "· 做空")) and after.startswith("（"):
            continue
        parts.extend((text[start:match.start()], stock_label(code, name)))
        start = match.end()
    return "".join([*parts, text[start:]])


def label_delivery(content, title, push_content):
    """Cover free-text alerts (including task errors) before persistence and push."""
    texts = [text for text in (content, title, push_content) if text]
    codes = {code for text in texts for code in message_codes(text)}
    if not codes:
        return content, title, push_content
    from finance_analysis.database.repositories.stock import InstrumentRepository

    names = dict.fromkeys(codes)
    try:
        names.update(InstrumentRepository().names_by_codes(codes))
    except Exception:
        logger.warning("通知无法取得证券名称", exc_info=True)
    return (
        label_message(content, names),
        label_message(title, names) if title else title,
        label_message(push_content, names) if push_content else push_content,
    )
