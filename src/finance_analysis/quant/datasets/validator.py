"""Strict validation before a dataset becomes trainable."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd

from finance_analysis.market_review.trading_calendar import get_trading_days_between


def validate_market_calendar(market, date_from, date_to, dates):
    """Qlib counts positions in day.txt. A missing session shifts every return spanning the gap."""
    expected = get_trading_days_between(market.lower(), date_from, date_to)
    if not expected:
        raise ValueError(f"{market} 在 {date_from} 至 {date_to} 内没有交易日")
    observed = pd.DatetimeIndex(dates)
    if observed.hasnans:
        raise ValueError(f"{market} 交易日历存在无效日期")
    actual = list(observed.date)
    if actual != expected:
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        if missing:
            raise ValueError(f"{market} 行情缺少 {len(missing)} 个交易日，首个缺口为 {missing[0]}")
        if extra:
            raise ValueError(f"{market} 行情包含非交易日或区间外日期 {extra[0]}")
        raise ValueError(f"{market} 交易日历存在重复日期或顺序错误")
    return pd.DatetimeIndex(expected)


def validate_market_history(frame, config, date_from, date_to):
    """Require a complete market calendar and benchmarks while allowing individual stock gaps."""
    dates = sorted(frame["datetime"].unique())
    calendar = validate_market_calendar(config.market, date_from, date_to, dates)
    for code in sorted(config.benchmark_dependencies):
        prices = frame[frame["instrument"] == code]
        observed = prices["datetime"]
        missing = calendar.difference(pd.DatetimeIndex(observed))
        if not missing.empty:
            raise ValueError(f"{config.market} 基准 {code} 缺少 {missing[0].date()} 行情，请先完成日线同步")
        _validate_benchmark(code, prices.open.to_numpy(), prices.close.to_numpy())
    return calendar


def _valid_price(values):
    return (values > 0) & np.isfinite(values)


def _validate_benchmark(code, opens, closes):
    if not (_valid_price(opens) & _valid_price(closes)).all():
        raise ValueError(f"基准 {code} 的开盘价或收盘价缺失或无效")


def _has_mature_labels(opens, closes):
    # Match the worker: 60 warm-up sessions, T close, T+1 open and T+5 close.
    if len(closes) <= 65:
        return False
    valid = _valid_price(closes)
    return (valid[60:-5] & _valid_price(opens[61:-4]) & valid[65:]).mean() >= 0.9


def training_eligible_codes(frame, calendar, codes):
    eligible = set()
    for code, group in frame[frame.instrument.isin(codes)].groupby("instrument"):
        stock = group.set_index(pd.to_datetime(group.datetime)).reindex(calendar)
        if _has_mature_labels(stock.open.to_numpy(), stock.close.to_numpy()):
            eligible.add(code)
    return eligible


def legacy_training_codes(root, calendar, config, codes):
    """Read only frozen label inputs for snapshots predating the coverage report."""
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    candidates = codes.intersection(manifest.get("symbols", ()))
    benchmarks = config.benchmark_dependencies
    if not benchmarks.issubset(manifest.get("benchmark_codes", ())):
        raise ValueError("训练工件缺少必要的基准")
    source = root / "source/daily.csv"
    if source.is_file():
        bars = pd.read_csv(source, usecols=["instrument", "datetime", "open", "close"], parse_dates=["datetime"])
        validate_market_history(bars, config, calendar[0].date(), calendar[-1].date())
        return training_eligible_codes(bars, calendar, candidates)

    def read_field(code, field):
        values = np.fromfile(root / "features" / code.lower() / f"{field}.day.bin", dtype="<f4")
        if len(values) < 2 or not float(values[0]).is_integer():
            raise ValueError(f"训练工件的 {code} 日线偏移无效")
        start = int(values[0])
        end = start + len(values) - 1
        if not 0 <= start < end <= len(calendar):
            raise ValueError(f"训练工件的 {code} 日线越界")
        aligned = np.full(len(calendar), np.nan)
        aligned[start:end] = values[1:]
        return aligned

    listed = {line.split("\t")[0] for line in (root / "instruments/all.txt").read_text().splitlines()}
    if not benchmarks.issubset(listed):
        raise ValueError("训练工件缺少必要的基准")
    for code in sorted(benchmarks):
        _validate_benchmark(code, read_field(code, "open"), read_field(code, "close"))
    return {code for code in candidates & listed if _has_mature_labels(read_field(code, "open"), read_field(code, "close"))}


def validate_daily_bars(
    frame: pd.DataFrame,
    expected_symbols: set[str],
    benchmark_codes: set[str],
) -> dict:
    errors, warnings = [], []
    required = {"instrument", "datetime", "open", "high", "low", "close", "volume"}
    if missing := required - set(frame.columns): errors.append(f"missing columns: {sorted(missing)}")
    if not errors:
        if frame.duplicated(["instrument", "datetime"]).any(): errors.append("duplicate instrument/datetime rows")
        if frame[list({"open", "high", "low", "close"})].isna().any().any(): errors.append("missing OHLC")
        invalid = (frame[["open", "high", "low", "close"]] <= 0).any(axis=1) | (frame["high"] < frame[["open", "close", "low"]].max(axis=1)) | (frame["low"] > frame[["open", "close", "high"]].min(axis=1))
        if invalid.any(): errors.append(f"invalid OHLC rows: {int(invalid.sum())}")
        if (frame["volume"] < 0).any(): errors.append("negative volume")
        if not frame.sort_values(["instrument", "datetime"]).index.equals(frame.index): errors.append("rows are not time sorted")
        actual = set(frame["instrument"].unique())
        if missing_symbols := expected_symbols - actual: errors.append(f"missing instruments: {sorted(missing_symbols)}")
        if missing_benchmarks := benchmark_codes - actual: errors.append(f"missing benchmarks: {sorted(missing_benchmarks)}")
        counts = frame.groupby("instrument")["datetime"].count()
        if len(counts) and counts.min() < counts.max() * 0.6: warnings.append("one or more instruments have large date gaps")
    return {"valid": not errors, "errors": errors, "warnings": warnings, "row_count": len(frame), "symbol_count": int(frame["instrument"].nunique()) if "instrument" in frame else 0}
