"""Offline export only. Run in the pinned finance_discovery environment from the FA repository root."""

from pathlib import Path
import csv
import json
import sys
import numpy as np
import pandas as pd

OUTPUT = Path("src/finance_analysis/performance/ledgers")
REASONS = {1: "策略信号", 2: "保护止损", 3: "金字塔加仓", 4: "强平", 5: "再平衡"}


def export(panel, trades, key, mode, benchmark):
    """Allocate carry and entry costs to reductions; funding precedes fills at a bar boundary."""
    rows = []
    for (symbol, _sleeve), group in trades.groupby(["symbol", "sleeve"]):
        j = list(panel.symbols).index(symbol)
        valid = panel.valid[:, j]
        close = pd.Series(np.where(valid, panel.c[:, j], np.nan)).ffill().to_numpy()
        mark = np.where(panel.fm[:, j] > 0, panel.fm[:, j], np.where(valid, panel.o[:, j], np.roll(close, 1)))
        carry = np.nan_to_num(panel.fr[:, j] * mark)
        qty = 0.0
        for fill in group.itertuples():
            t = panel.ms.searchsorted(fill.ms)
            dq, px = fill.signed_qty, fill.price
            slip = abs(dq) * abs(px - px / (1 + np.sign(dq) * 0.00015))
            if qty:
                funding += qty * carry[last + 1 : t + 1].sum()
                # Only completed bars. Never use a stop bar's post-exit high/low.
                prices = close[last:t][valid[last:t]]
                ret = np.sign(qty) * (np.append(prices, px) / basis - 1)
                mfe, mae = max(mfe, ret.max()), min(mae, ret.min())
            last = t
            if not qty:
                basis, opened, leverage, reason = px, fill.ms, fill.leverage, fill.reason
                fees, slippage, funding, mfe, mae = 0.0, 0.0, 0.0, 0.0, 0.0
            if qty * dq >= 0:
                basis = (qty * basis + dq * px) / (qty + dq)
                fees += fill.fee
                slippage += slip
            else:
                fraction = abs(dq / qty)
                assert fraction <= 1.0000001
                assert abs(fill.realized_pnl + dq * (px - basis)) < 1e-5
                rows.append(
                    [
                        opened,
                        fill.ms,
                        symbol,
                        -dq,
                        basis,
                        px,
                        fill.realized_pnl,
                        fees * fraction + fill.fee,
                        funding * fraction,
                        slippage * fraction + slip,
                        mfe,
                        mae,
                        leverage,
                        REASONS[reason],
                        REASONS[fill.reason],
                        benchmark.get(opened // 86400000, "未知"),
                    ]
                )
                fees *= 1 - fraction
                funding *= 1 - fraction
                slippage *= 1 - fraction
            qty += dq
            if abs(qty * px) < 1e-6:
                qty = 0.0
    with (OUTPUT / f"{key}-{mode}.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(
            "opened closed symbol quantity entry exit gross fee funding slippage mfe mae leverage entry_reason exit_reason regime".split()
        )
        for row in sorted(rows, key=lambda r: r[1]):
            writer.writerow([format(x, ".13g") if isinstance(x, float) else x for x in row])


def regimes(panel):
    prices = pd.Series(np.where(panel.valid[:, 0], panel.c[:, 0], np.nan), index=panel.ms // 86400000)
    moves = prices.groupby(level=0).last().shift(1).pct_change(20, fill_method=None).dropna()
    return {day: "上涨" if move >= 0.03 else "下跌" if move <= -0.03 else "震荡" for day, move in moves.items()}


def main(root):
    sys.path.insert(0, str(root / "experiments/2026-12-11-codex-fa-1to20x-refactor/v3"))
    import export_v3_final as v

    benchmark = regimes(v.c.load15(["BTCUSDT"], v.c.END))
    cfg = v.lock()
    catalog = json.loads(Path("src/finance_analysis/crypto_strategy/research_v2.json").read_text())
    for i, key in enumerate(v.c.KEYS):
        p = v.c.load15(v.c.POOLS[i][: cfg[key]["variant"]] if i == 2 else v.c.POOLS[i], v.c.END)
        prep = v.engines.prepare(p, i, cfg[key]["variant"])
        for mode in ["fixed", "flexible"]:
            ms, r = (
                v.engines.execute(p, prep, i, cfg[key], v.c.START, 1)
                if mode == "fixed"
                else v.e3.execute(p, prep, i, {**cfg[key], **v.WINNERS[key]}, v.c.START, record=True)
            )
            tr = v.s2.trades(p, r)
            _, rec = v.s2.reconcile(p, ms, r, tr)
            met = v.s2.measures(ms, r, 15)
            ref = catalog[key]
            print(key, mode, met["cagr_pct"], rec["max_abs_daily_equity_diff"], len(tr), tr.reason.unique(), flush=True)
            assert abs(met["cagr_pct"] - ref[("fixed_1x" if mode == "fixed" else mode) + "_cagr_pct"]) < 1e-8
            assert rec["max_abs_daily_equity_diff"] < 1e-6
            export(p, tr, key, mode, benchmark)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
