"""Offline export only. Run in the pinned finance_discovery environment from the FA repository root."""

from pathlib import Path
import csv
import os
import shutil
import tempfile
import sys
import numpy as np
import pandas as pd

OUTPUT = Path("src/finance_analysis/performance/ledgers")
REASONS = {
    1: "策略信号",
    2: "金字塔加仓",
    20: "初始止损",
    21: "锁盈止损",
    22: "追踪止损",
    23: "提前退出",
    24: "分批止盈",
    3: "金字塔加仓",
    4: "强平",
    5: "再平衡",
}


def export(panel, trades, key, mode, benchmark):
    """Allocate carry and entry costs to reductions; funding precedes fills at a bar boundary."""
    rows = []
    for (symbol, _sleeve), group in trades.groupby(["symbol", "sleeve"]):
        j = list(panel.symbols).index(symbol)
        valid = panel.valid[:, j]
        close = pd.Series(np.where(valid, panel.c[:, j], np.nan)).ffill().to_numpy()
        mark = np.where(panel.fm[:, j] > 0, panel.fm[:, j], np.where(valid, panel.o[:, j], np.roll(close, 1)))
        carry = np.nan_to_num(panel.fr[:, j] * mark)
        qty = basis = funding = mfe = mae = 0.0
        last = 0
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
    """The research modules create output directories on import. Isolate those side effects."""
    source = root / "data/runs/2026-12-21-three-markets-4x3/perp"
    if (source / "r2_research_v2_export.json").read_bytes() != (
        OUTPUT.parents[1] / "crypto_strategy/research_v2.json"
    ).read_bytes():
        raise ValueError("Research snapshot does not match the FA catalog")
    with tempfile.TemporaryDirectory() as work:
        sys.dont_write_bytecode = True
        os.environ["NUMBA_CACHE_DIR"] = str(Path(work) / "cache")
        for module in source.glob("*.py"):
            shutil.copyfile(module, Path(work) / module.name)
        sys.path.insert(0, work)
        import r2_final_lock as v

        signals, cash = v.pdt.load_2026_1m()
        assert cash.symbols[0] == "BTCUSDT"
        benchmark = regimes(cash)
        for index, spec in enumerate(v.LOCKED_SPECS, 1):
            panel = v.pdt.slice_panel_syms(cash, spec["syms"])
            for mode, label in (("1x", "fixed"), ("flex", "flexible")):
                trades = pd.read_parquet(source / f"ledgers/trades_perp-{index}_1m_{mode}.parquet")
                trades["sleeve"] = 0
                if index == 1:
                    # The parquet omits the sleeve id. Recover it only after verifying fill alignment.
                    sig = v.pdt.slice_panel_syms(signals, spec["syms"])
                    _, raw, _ = v.run_raw(spec["name"], sig, panel, v.pdt.START_2026, mode=mode)
                    fields = ("ms", "side", "qty", "price", "fee", "realized_pnl", "reason", "leverage")
                    for name, column in zip(fields, (23, 25, 26, 27, 28, 29, 30, 31), strict=True):
                        np.testing.assert_allclose(trades[name], raw[column], rtol=1e-10, atol=1e-8)
                    trades["sleeve"] = raw[34]
                export(panel, trades, spec["fa_key"], label, benchmark)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
