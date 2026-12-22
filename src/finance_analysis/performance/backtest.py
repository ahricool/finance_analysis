"""Immutable research ledgers, scoped by key/mode, indexed by close time once per worker."""

import csv
from bisect import bisect_left
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo
from functools import lru_cache
from pathlib import Path

from finance_analysis.crypto_strategy.catalog import CATALOG, RESEARCH_ROUND
from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES, definition
from .metrics import Trade, UNKNOWN

START = datetime(2026, 1, 1, tzinfo=UTC)
END = datetime(2026, 12, 9, 7, tzinfo=UTC)
VERSION = "2026-12-22-high-cagr-factors"


ZONES = {"CN": "Asia/Shanghai", "US": "America/New_York", "contract": "UTC"}


def window(market):
    if market == "contract":
        return START, END, 100_000.0
    zone = ZoneInfo(ZONES[market])
    start = datetime(2022, 10, 10, tzinfo=zone)
    end = datetime(2026, 12, 12, tzinfo=zone)
    return start.astimezone(UTC), end.astimezone(UTC), 1_000_000.0


def range_dates(market):
    start, end, _ = window(market)
    zone = ZoneInfo(ZONES[market])
    return dict(
        start=start.astimezone(zone).date().isoformat(),
        end=(end - timedelta(microseconds=1)).astimezone(zone).date().isoformat(),
    )


@lru_cache(maxsize=16)
def ledger(market, strategy, mode):
    if market == "contract":
        if RESEARCH_ROUND != VERSION or strategy not in CATALOG or mode not in ("fixed", "flexible"):
            return ()
        prefix = ""
    elif market in ("CN", "US") and mode == "fixed" and definition(strategy, market, ACTIVE_STRATEGIES):
        prefix = f"{market}-"
    else:
        return ()
    path = Path(__file__).with_name("ledgers") / f"{prefix}{strategy}-{mode}.csv"
    with path.open(encoding="utf-8") as file:
        return tuple(
            Trade(
                symbol=r["symbol"],
                name=r.get("name") or None,
                entry_score=float(r["entry_score"]) if r.get("entry_score") else None,
                factor_bucket=r.get("factor_bucket") or UNKNOWN,
                opened=datetime.fromtimestamp(int(r["opened"]) / 1000, UTC),
                closed=datetime.fromtimestamp(int(r["closed"]) / 1000, UTC),
                leverage=int(r["leverage"]),
                regime=r["regime"],
                entry_reason=r["entry_reason"],
                exit_reason=r["exit_reason"],
                **{
                    k: float(r[k])
                    for k in ("quantity", "entry", "exit", "gross", "fee", "funding", "slippage", "mfe", "mae")
                },
            )
            for r in csv.DictReader(file)
        )


def history(market, strategy, mode, start, end, symbol):
    rows = ledger(market, strategy, mode)
    left, right = (bisect_left(rows, t, key=lambda row: row.closed) for t in (start, end))
    return [row for row in rows[left:right] if not symbol or row.symbol == symbol]
