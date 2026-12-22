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


FIELDS = (
    "opened closed symbol quantity entry exit gross fee funding slippage mfe mae leverage "
    "entry_reason exit_reason regime name entry_score factor_bucket"
).split()
STOCKS = {
    "CN": dict(
        cn_dual20_s2_tilt65="H1_p5_b35_f1_B",
        cn_allmarket_20cm_bonus="H2_s2_w65_b35_A",
        cn_allmarket_p60_n5="CN1_v2_br40",
        cn_largecap_s2_150m="H4_all_s2_B",
    ),
    "US": dict(
        regression_dd20="regression_dd20",
        us_resid_reg_5="Resid_reg_5",
        us_ndx100_p60_s4="P60_ndx_4",
        us_high52w_reg_5="High52_5",
    ),
}


def export_stocks(run):
    for market, mapping in STOCKS.items():
        zone, folder = ("Asia/Shanghai", "cn") if market == "CN" else ("America/New_York", "us/final4")
        for key, stem in mapping.items():
            data = pd.read_parquet(run / folder / "ledgers" / f"{market.lower()}_{stem}.parquet")
            for column in ("opened", "closed"):
                data[column] = [pd.Timestamp(f"{day} 09:30", tz=zone).value // 1_000_000 for day in data[column]]
            np.testing.assert_allclose(data.net, data.gross - data.fee, atol=1e-6)
            data["leverage"] = 1
            data["funding"] = data["slippage"] = 0
            data.sort_values("closed", kind="stable")[FIELDS].to_csv(OUTPUT / f"{market}-{key}-fixed.csv", index=False)


def bucket(score):
    if abs(score) >= 1:
        return "强信号(|s|≥1.0)"
    return "中信号(0.5–1.0)" if abs(score) >= 0.5 else "常规信号(<0.5)"


def export(panel, trades, key, mode, benchmark, events):
    """Allocate carry and entry costs to reductions; funding precedes fills at a bar boundary."""
    rows = []
    for (symbol, _sleeve), group in trades.groupby(["symbol", "sleeve"]):
        j = list(panel.symbols).index(symbol)
        valid = panel.valid[:, j]
        close = pd.Series(np.where(valid, panel.c[:, j], np.nan)).ffill().to_numpy()
        settlements = events[events.symbol == symbol]
        carry = np.zeros(len(close))
        np.add.at(carry, panel.ms.searchsorted(settlements.ms), settlements.unit_cash)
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
                score = fill.entry_score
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
                        "",
                        score,
                        bucket(score),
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
        writer.writerow(FIELDS)
        for row in sorted(rows, key=lambda r: r[1]):
            writer.writerow(row)


def regimes(panel):
    prices = pd.Series(np.where(panel.valid[:, 0], panel.c[:, 0], np.nan), index=panel.ms // 86400000)
    moves = prices.groupby(level=0).last().shift(1).pct_change(20, fill_method=None).dropna()
    return {day: "上涨" if move >= 0.03 else "下跌" if move <= -0.03 else "震荡" for day, move in moves.items()}


def main(root):
    """The research modules create output directories on import. Isolate those side effects."""
    run = root / "data/runs/2026-12-22-high-cagr-factors"
    source = run / "perp"
    if (source / "perp_research_v3_export.json").read_bytes() != (
        OUTPUT.parents[1] / "crypto_strategy/research_v2.json"
    ).read_bytes():
        raise ValueError("Research snapshot does not match the FA catalog")
    with tempfile.TemporaryDirectory() as work:
        sys.dont_write_bytecode = True
        os.environ["NUMBA_CACHE_DIR"] = str(Path(work) / "cache")
        # The frozen run imports the canonical price/funding loader from the preceding round.
        loader = run.parent / "2026-12-21-three-markets-4x3/perp/perp_data.py"
        shutil.copyfile(loader, Path(work) / loader.name)
        sys.path.insert(0, work)
        import perp_data

        cash, _ = perp_data.load_2026_1m()
        assert cash.symbols[0] == "BTCUSDT"
        benchmark = regimes(cash)
        events = pd.read_parquet(source / "funding_1m.parquet")
        keys = (
            "fa_dual_alpha_beta_1x",
            "tradfi_trend_recovery_4h_1x",
            "fa_corr_swing_12h_1x",
            "turtle_border_pyramid_1x",
        )
        for index, key in enumerate(keys, 1):
            for mode, label in (("1x", "fixed"), ("flex", "flexible")):
                trades = pd.read_parquet(source / f"ledgers/trades_perp-{index}_1m_{mode}.parquet")
                assert trades.strategy.eq(key).all() and np.isfinite(trades.entry_score).all()
                export(cash, trades, key, label, benchmark, events)
        export_stocks(run)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
