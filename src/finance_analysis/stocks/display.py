"""Stock identities for user-facing text."""
from finance_analysis.stocks.reference_data.mapping import is_meaningful_stock_name


def stock_label(code: str, name: str | None = None) -> str:
    name = " ".join((name or "").split())
    return f"{code} - {name if is_meaningful_stock_name(name, code) else '名称暂缺'}"
