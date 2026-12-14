"""Immutable research ledgers, scoped by key/mode, indexed by close time once per worker."""

import csv
from bisect import bisect_left
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from finance_analysis.crypto_strategy.catalog import CATALOG, RESEARCH_ROUND
from .metrics import Trade

START = datetime(2026, 1, 1, tzinfo=UTC)
END = datetime(2026, 12, 9, 7, tzinfo=UTC)
VERSION = "2026-12-11-codex-fa-1to20x-refactor/v3"


@lru_cache(maxsize=8)
def ledger(strategy, mode):
    path = Path(__file__).with_name("ledgers") / f"{strategy}-{mode}.csv"
    if RESEARCH_ROUND != VERSION or strategy not in CATALOG or mode not in ("fixed", "flexible") or not path.exists():
        return ()
    with path.open(encoding="utf-8") as file:
        return tuple(
            Trade(
                symbol=r["symbol"],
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


def history(strategy, mode, start, end, symbol):
    rows = ledger(strategy, mode)
    left, right = (bisect_left(rows, t, key=lambda row: row.closed) for t in (start, end))
    return [row for row in rows[left:right] if not symbol or row.symbol == symbol]
