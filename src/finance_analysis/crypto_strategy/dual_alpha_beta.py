"""Production implementation of S1_DualAlphaBeta_50_50 (1.00x unleveraged dual-sleeve CTA).

Macro pool & research clusters; 50% Engine Alpha (8h) + 50% Engine Beta (12h) projected via
chronological FillEvents onto SimulationTrade. Costs: 4.0bp (NVDA 2.5bp) + 1.5bp slip + floored-minute
idempotent funding settlements. Note: unlike offline research's padded zero-log-price array on newly listed
symbols, production only uses actual traded history (no synthetic pre-listing momentum).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
import logging
import math
import time

from finance_analysis.crypto_strategy.protection import partial_price, protected
from finance_analysis.crypto_strategy.catalog import (
    TP_FRACTION,
    RESEARCH_ROUND,
    CATALOG,
    DUAL_ALPHA_BETA,
    FLEX_GROSS_CAP,
    MARGIN_ROOM,
    SOXL_SQBOX,
    leverage_parameters,
)
from finance_analysis.crypto_strategy.dual_specs import ALPHA_SPEC, BETA_SPEC, SLEEVE_SPECS, SleeveSpec
from finance_analysis.crypto_strategy.flexible_leverage import (
    CLUSTERS, flexible_leverage, holding_ceiling, rebalance_quantity, resized_basis, realized_corr_mult as _realized_corr_mult,
)
from finance_analysis.contracts.metrics import DAY, HOUR, MINUTE
from finance_analysis.database.models.crypto_simulation import SimulationTrade
from finance_analysis.integrations.crypto.binance import BinanceClient
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa
from finance_analysis.paper_trade.strategy import D

logger = logging.getLogger(__name__)

TR_EQUIV_MULT = 1.32
EMA_SPANS = (24.0, 48.0, 96.0, 192.0, 384.0, 768.0)
EMA_ALPHAS = tuple(2.0 / (span + 1.0) for span in EMA_SPANS)
ST_MULTS = (2.0, 2.8, 3.5)
MIN_HOURLY_BARS = 36
PORTFOLIO_WINDOW_MS = 180_000
# Research ignores simulated fills below 5 USDT in a 100,000 USDT sleeve.
MIN_FILL_FRACTION_OF_INITIAL_CAPITAL = D(5) / D(100_000)

# Research-audited FA Paper Trade taker fee (bps) & slippage (bps)
DEFAULT_FEE_BPS = D("4.0")
FA_PAPER_FEE_BPS = {"NVDAUSDT": D("2.5")}
SLIP_BPS = D("1.5")
SLIP_RATE = SLIP_BPS / D("10000")

RESEARCH_FILL_ORDER = CATALOG[DUAL_ALPHA_BETA]["declared_symbols"]
SYMBOL_CLUSTER = CLUSTERS
CLUSTER_MAP = SYMBOL_CLUSTER


def fee_rate_for(symbol: str) -> Decimal:
    return FA_PAPER_FEE_BPS.get(symbol, DEFAULT_FEE_BPS) / D("10000")


def exec_price_with_slip(raw_px: Decimal, side: int) -> Decimal:
    """Apply exact research adverse slippage (1.5bp): BUY pays higher, SELL receives lower."""
    return raw_px * (D(1) + SLIP_RATE) if side > 0 else raw_px * (D(1) - SLIP_RATE)


@dataclass(frozen=True)
class FillEvent:
    """Immutable sleeve execution event used to project exact trades onto the unified net ledger."""
    sleeve: str
    symbol: str
    dq: Decimal           # Signed quantity delta (>0 BUY, <0 SELL)
    exec_price: Decimal   # Actual execution price (including slippage)
    fee: Decimal          # Exact commission in USDT
    reason: str
    event_time: int
    quote_time: int


class HourlyFundingCache:
    """Bounded background cache for 1h klines and paginated funding history off the 5s loop."""

    RETRY_BACKOFF_SECONDS = (30.0, 60.0, 120.0)
    FUNDING_FOLLOWUP_DELAYS = (30.0, 90.0)
    MAX_HOURLY_BARS = 1020
    FUNDING_RETENTION_MS = 14 * DAY

    def __init__(self, client_factory=None):
        self._client_factory = client_factory or BinanceClient
        self._symbols: set[str] = set()
        # sym -> (synced_hour_end, hourly_rows, funding_rows)
        self._data: dict[str, tuple[int, list[dict], list[dict]]] = {}
        # sym -> (next_retry_mono, consecutive_failures)
        self._failures: dict[str, tuple[float, int]] = {}
        # sym -> (hour_end, attempts, next_followup_mono) for delayed HH:00 funding publication
        self._funding_followups: dict[str, tuple[int, int, float]] = {}
        self._wakeup: asyncio.Event | None = None

    def set_symbols(self, symbols: list[str] | set[str]) -> None:
        native = set(symbols).intersection(
            s for key, preset in CATALOG.items() if key != SOXL_SQBOX for s in preset["declared_symbols"]
        )
        removed = self._symbols - native
        if removed:
            for sym in removed:
                self._data.pop(sym, None)
                self._failures.pop(sym, None)
                self._funding_followups.pop(sym, None)
        added = native - self._symbols
        self._symbols = native
        if added and self._wakeup is not None:
            self._wakeup.set()

    def get(self, symbol: str) -> tuple[int, list[dict], list[dict]]:
        return self._data.get(symbol, (0, [], []))

    def clear(self) -> None:
        self._symbols.clear()
        self._data.clear()
        self._failures.clear()
        self._funding_followups.clear()

    def _schedule_failure(self, sym: str) -> None:
        if sym not in self._symbols:
            return
        _old_retry, fail_cnt = self._failures.get(sym, (0.0, 0))
        idx = min(fail_cnt, len(self.RETRY_BACKOFF_SECONDS) - 1)
        self._failures[sym] = (time.monotonic() + self.RETRY_BACKOFF_SECONDS[idx], fail_cnt + 1)

    async def refresh_due_once(self, now_ms: int, client=None) -> int:
        """Refresh stale symbols (verifying actual closed `hour_end - HOUR` bar) and delayed funding follow-ups."""
        hour_end = (now_ms // HOUR) * HOUR
        mono = time.monotonic()
        due_full: list[str] = []
        due_fund: list[str] = []
        for sym in sorted(self._symbols):
            synced_h, _h, _f = self._data.get(sym, (0, [], []))
            if synced_h < hour_end:
                retry_at, _cnt = self._failures.get(sym, (0.0, 0))
                if mono >= retry_at:
                    due_full.append(sym)
            else:
                fu = self._funding_followups.get(sym)
                if fu is not None and fu[0] == hour_end and mono >= fu[2]:
                    due_fund.append(sym)
        if not due_full and not due_fund:
            return 0

        owned_client = client is None
        cli = self._client_factory() if owned_client else client
        sem = asyncio.Semaphore(4)

        async def _merge_funding(sym: str, prev_f: list[dict]) -> list[dict]:
            fund_start = hour_end - self.FUNDING_RETENTION_MS
            fresh_f = await cli.funding_history(sym, start=fund_start, limit=1000, end=now_ms)
            merged_f = {int(r["timestamp"]): r for r in prev_f if int(r["timestamp"]) >= fund_start}
            for r in fresh_f:
                merged_f[int(r["timestamp"])] = r
            return [merged_f[ts] for ts in sorted(merged_f)]

        def _update_funding_followup(sym: str, funding_rows: list[dict], attempts_done: int) -> None:
            latest_f_min = max((_floor_min(int(r["timestamp"])) for r in funding_rows), default=0)
            if latest_f_min >= hour_end or attempts_done >= len(self.FUNDING_FOLLOWUP_DELAYS):
                self._funding_followups.pop(sym, None)
            else:
                delay = self.FUNDING_FOLLOWUP_DELAYS[attempts_done]
                self._funding_followups[sym] = (hour_end, attempts_done + 1, time.monotonic() + delay)

        async def _fetch_full(sym: str) -> int:
            if sym not in self._symbols:
                return 0
            async with sem:
                if sym not in self._symbols:
                    return 0
                prev_sync, prev_h, prev_f = self._data.get(sym, (0, [], []))
                try:
                    if prev_h and len(prev_h) >= 800:
                        tail_start = max(hour_end - 48 * HOUR, int(prev_h[-1]["timestamp"]))
                        fresh_h = await cli.hourly_klines(sym, tail_start, limit=60, end=hour_end - 1)
                        merged_h = {int(b["timestamp"]): b for b in prev_h}
                        for b in fresh_h:
                            merged_h[int(b["timestamp"])] = b
                        cutoff = hour_end - self.MAX_HOURLY_BARS * HOUR
                        hourly_rows = [merged_h[ts] for ts in sorted(merged_h) if cutoff <= ts < hour_end]
                    else:
                        start_h = hour_end - 1000 * HOUR
                        hourly_rows = await cli.hourly_klines(sym, start_h, limit=1000, end=hour_end - 1)

                    funding_rows = await _merge_funding(sym, prev_f)
                    latest_bar_ts = max(
                        (int(b["timestamp"]) for b in hourly_rows if int(b["timestamp"]) < hour_end),
                        default=0,
                    )
                    if sym not in self._symbols:
                        return 0
                    # Empty or stale HTTP 200 (missing `hour_end - HOUR` bar) must NOT mark `hour_end` fresh.
                    if not hourly_rows or latest_bar_ts < hour_end - HOUR:
                        stale_sync = min(prev_sync, latest_bar_ts + HOUR) if latest_bar_ts > 0 else prev_sync
                        self._data[sym] = (stale_sync, hourly_rows or prev_h, funding_rows)
                        self._schedule_failure(sym)
                        return 0

                    self._data[sym] = (hour_end, hourly_rows, funding_rows)
                    self._failures.pop(sym, None)
                    _update_funding_followup(sym, funding_rows, 0)
                    return 1
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self._schedule_failure(sym)
                    logger.warning("DualAlphaBeta background refresh failed for %s", sym)
                    return 0

        async def _fetch_funding_only(sym: str) -> int:
            if sym not in self._symbols:
                return 0
            async with sem:
                if sym not in self._symbols:
                    return 0
                synced_h, prev_h, prev_f = self._data.get(sym, (0, [], []))
                fu = self._funding_followups.get(sym)
                attempts = fu[1] if fu is not None else len(self.FUNDING_FOLLOWUP_DELAYS)
                try:
                    funding_rows = await _merge_funding(sym, prev_f)
                    if sym in self._symbols:
                        self._data[sym] = (synced_h, prev_h, funding_rows)
                        _update_funding_followup(sym, funding_rows, attempts)
                        return 1
                    return 0
                except asyncio.CancelledError:
                    raise
                except Exception:
                    _update_funding_followup(sym, prev_f, attempts)
                    return 0

        try:
            res_full = await asyncio.gather(*(_fetch_full(sym) for sym in due_full))
            res_fund = await asyncio.gather(*(_fetch_funding_only(sym) for sym in due_fund))
            return sum(res_full) + sum(res_fund)
        finally:
            if owned_client:
                await cli.close()

    async def run(self, stop: asyncio.Event) -> None:
        wakeup = asyncio.Event()
        self._wakeup = wakeup
        try:
            while not stop.is_set():
                wakeup.clear()
                try:
                    now_ms = time.time_ns() // 1_000_000
                    await self.refresh_due_once(now_ms)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("DualAlphaBeta background refresher cycle failed")

                if wakeup.is_set() or stop.is_set():
                    continue
                now_ms = time.time_ns() // 1_000_000
                hour_end = (now_ms // HOUR) * HOUR
                next_hour_ms = hour_end + HOUR
                sleep_s = max(1.0, (next_hour_ms + 5_000 - now_ms) / 1000.0)
                mono = time.monotonic()
                for sym in self._symbols:
                    synced_h = self._data.get(sym, (0, [], []))[0]
                    if synced_h < hour_end:
                        retry_at = self._failures.get(sym, (0.0, 0))[0]
                        sleep_s = min(sleep_s, max(1.0, retry_at - mono))
                    else:
                        fu = self._funding_followups.get(sym)
                        if fu is not None and fu[0] == hour_end:
                            sleep_s = min(sleep_s, max(1.0, fu[2] - mono))
                wait_stop = asyncio.create_task(stop.wait())
                wait_wake = asyncio.create_task(wakeup.wait())
                try:
                    await asyncio.wait({wait_stop, wait_wake}, timeout=sleep_s, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in (wait_stop, wait_wake):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(wait_stop, wait_wake, return_exceptions=True)
        finally:
            if self._wakeup is wakeup:
                self._wakeup = None


_EXT_ATR_CACHE: dict[tuple[str, int, int, int], dict[int, float]] = {}


def _floor_min(ts_ms: int) -> int:
    return (int(ts_ms) // MINUTE) * MINUTE


def _cached_ext_atr_map(sym: str, hourly_rows: list[dict], hour_now: int) -> dict[int, float]:
    """Compute `latest_closed_ext_atr_map` once per `(symbol, hour_now, history_revision)`."""
    if not hourly_rows:
        return {}
    last_ts = int(hourly_rows[-1].get("timestamp", 0) or 0)
    key = (sym, hour_now, len(hourly_rows), last_ts)
    cached = _EXT_ATR_CACHE.get(key)
    if cached is not None:
        return cached
    for old_k in [k for k in _EXT_ATR_CACHE if k[0] == sym]:
        _EXT_ATR_CACHE.pop(old_k, None)
    if len(_EXT_ATR_CACHE) >= 64:
        _EXT_ATR_CACHE.clear()
    computed = latest_closed_ext_atr_map(hourly_rows, hour_now)
    _EXT_ATR_CACHE[key] = computed
    return computed


def _clip(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else (hi if value > hi else value)


def _parse_hourly_bars(rows: list[dict], end: int) -> list[tuple[int, float, float, float, float, float, float, float]]:
    """Return strictly closed hourly bars (`timestamp + HOUR <= end`) on a dense 1h grid, split-adjusted causally."""
    by_ts: dict[int, tuple[int, float, float, float, float, float, float, float]] = {}
    for row in rows:
        parsed = fa.parse_candle(row)
        if parsed is None:
            continue
        ts, o, h, lo, c, v, q = parsed
        if ts % HOUR != 0 or ts + HOUR > end:
            continue
        try:
            tbq = float(row.get("taker_buy_turnover", 0.0) or 0.0)
        except (TypeError, ValueError):
            tbq = 0.0
        if not math.isfinite(tbq) or tbq < 0.0:
            tbq = 0.0
        if q > 0.0:
            tbq = min(tbq, q)
        by_ts[ts] = (ts, o, h, lo, c, v, q, tbq)

    if not by_ts:
        return []
    sorted_ts = sorted(by_ts)
    ordered = [by_ts[ts] for ts in sorted_ts]
    raw_7 = [(b[0], b[1], b[2], b[3], b[4], b[5], b[6]) for b in ordered]
    norm_7 = fa.normalize_splits(raw_7)
    norm_by_ts = {
        n[0]: (n[0], n[1], n[2], n[3], n[4], n[5], n[6], orig[7])
        for n, orig in zip(norm_7, ordered, strict=True)
    }

    # Build dense 1h calendar grid (interior missing/maintenance hours marked q=0 -> valid=False)
    first_ts = sorted_ts[0]
    last_ts = sorted_ts[-1]
    if (last_ts - first_ts) // HOUR > 1200:
        first_ts = last_ts - 1200 * HOUR
    dense: list[tuple[int, float, float, float, float, float, float, float]] = []
    prev_c = norm_by_ts[sorted_ts[0]][4]
    ts_cur = first_ts
    while ts_cur <= last_ts:
        bar = norm_by_ts.get(ts_cur)
        if bar is not None:
            dense.append(bar)
            if bar[6] > 0.0 and bar[4] > 0.0:
                prev_c = bar[4]
        else:
            dense.append((ts_cur, prev_c, prev_c, prev_c, prev_c, 0.0, 0.0, 0.0))
        ts_cur += HOUR
    return dense


def _causal_annualized_funding_series(
    bar_timestamps: list[int],
    funding_rows: list[dict],
    live_funding_rate: float | None,
) -> list[float]:
    """Build strictly causal annualized funding rate aligned to `data_loader.py` hourly buckets.

    A settlement at `ts` belongs to hour bucket `f_hr = (ts // HOUR) * HOUR`, so bar `[bar_open, bar_open + HOUR)`
    only sees settlements strictly `< bar_open + HOUR` (never peeking at the `bar_open + HOUR` boundary settlement).
    """
    events: list[tuple[int, float]] = []
    for row in funding_rows or []:
        try:
            ts = int(row["timestamp"])
            rate = float(row["rate"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(rate):
            events.append((ts, rate))
    events.sort(key=lambda x: x[0])

    # Infer causal settlement interval (hours) matching `data_loader.py` (`round(diff_h)` clamped to [1, 24])
    ann_events: list[tuple[int, float]] = []
    if len(events) >= 2:
        first_dt = _clip(round((events[1][0] - events[0][0]) / float(HOUR)), 1.0, 24.0)
    else:
        first_dt = 8.0
    prev_ts: int | None = None
    for idx_e, (ts, rate) in enumerate(events):
        if idx_e == 0:
            dt_h = first_dt
        elif prev_ts is not None and ts > prev_ts:
            dt_h = _clip(round((ts - prev_ts) / float(HOUR)), 1.0, 24.0)
        else:
            dt_h = 8.0
        ann_events.append((ts, rate * (24.0 / dt_h) * 365.25))
        prev_ts = ts

    fallback = 0.0
    if not ann_events and live_funding_rate is not None and math.isfinite(float(live_funding_rate)):
        fallback = float(live_funding_rate) * (24.0 / 8.0) * 365.25

    out: list[float] = []
    idx = 0
    cur_ann = fallback
    n_ev = len(ann_events)
    for bar_open in bar_timestamps:
        bar_close = bar_open + HOUR
        while idx < n_ev and ann_events[idx][0] < bar_close:
            cur_ann = ann_events[idx][1]
            idx += 1
        out.append(cur_ann)
    return out


def compute_asset_snapshot(
    symbol: str,
    hourly_rows: list[dict],
    funding_rows: list[dict],
    end: int,
    *,
    live_funding_rate: float | None = None,
) -> dict | None:
    """Compute exact 1h causal indicators at bar close `<= end`, matching research `multi_engine.py`."""
    bars = _parse_hourly_bars(hourly_rows, end)
    if len(bars) < MIN_HOURLY_BARS:
        return None
    # The reference risk matrix is unavailable on an untraded hour.
    if bars[-1][0] + HOUR != end or bars[-1][6] <= 0:
        return None

    t_count = len(bars)
    ts_list = [b[0] for b in bars]
    ann_fr_list = _causal_annualized_funding_series(ts_list, funding_rows, live_funding_rate)

    log_c = [0.0] * t_count
    u_a = [0.0] * t_count
    co_a = [0.0] * t_count
    rs_a = [0.0] * t_count
    r_a = [0.0] * t_count
    v_ok = [False] * t_count
    q_a = [0.0] * t_count
    z_map: dict[int, float] = {}
    ext_by_close: dict[int, float] = {}

    ema = [0.0] * 6
    st_dir = [1.0, 1.0, 1.0]
    st_up = [0.0, 0.0, 0.0]
    st_dn = [0.0, 0.0, 0.0]

    ofi_ewm24 = 0.0
    ofi_ewm72 = 0.0
    fr_ewm48 = 0.0
    tr_ewm24 = 0.02
    ewm_var = 0.005 * 0.005
    prev_c = 0.0
    inited = False
    valid_bars = 0

    r_yz_cur = 0.02
    r_down_cur = 0.02
    r_up_cur = 0.02
    st_score_cur = 0.0
    ewmac_cur = 0.0
    tsmom_cur = 0.0
    ofi_cur = 0.0
    carry_net_cur = 0.0
    ext_atr_cur = 0.0
    ann_fr_cur = 0.0
    last_close = 0.0

    for t in range(t_count):
        ts, ot, ht, lt, ct, _vt, qt, bqt = bars[t]
        q_a[t] = qt
        is_valid = qt > 0.0 and ct > 0.0 and ot > 0.0
        v_ok[t] = is_valid
        if not is_valid:
            if t > 0:
                log_c[t] = log_c[t - 1]
            if valid_bars >= 36:
                ext_by_close[ts + HOUR] = ext_atr_cur
            continue

        valid_bars += 1
        lc = math.log(ct)
        log_c[t] = lc
        last_close = ct

        if not inited:
            inited = True
            prev_c = ct
            ema = [ct] * 6
            tr_ewm24 = max((ht - lt) / ct, 0.008)
            hl2 = 0.5 * (ht + lt)
            for s_i, mult in enumerate(ST_MULTS):
                st_up[s_i] = hl2 + mult * ct * 0.025
                st_dn[s_i] = hl2 - mult * ct * 0.025
            continue

        r1 = _clip(math.log(ct / prev_c), -0.25, 0.25)
        u = _clip(math.log(ot / prev_c), -0.20, 0.20)
        co = math.log(ct / ot)
        hi_m = max(ht, ct, ot)
        lo_m = min(lt, ct, ot)
        rs = max(0.0, math.log(hi_m / ct) * math.log(hi_m / ot) + math.log(lo_m / ct) * math.log(lo_m / ot))

        r_a[t] = r1
        u_a[t] = u
        co_a[t] = co
        rs_a[t] = rs

        prior_sd = max(math.sqrt(ewm_var), 0.0008)
        zr = _clip(r1 / prior_sd, -3.5, 3.5)
        if ts + HOUR > end - 14 * DAY:
            z_map[ts] = zr
        ewm_var = 0.97 * ewm_var + 0.03 * r1 * r1

        tr_frac = max(ht - lt, abs(ht - prev_c), abs(lt - prev_c)) / prev_c
        tr_ewm24 = (2.0 / 49.0) * tr_frac + (1.0 - 2.0 / 49.0) * tr_ewm24
        r_tr_val = _clip(tr_ewm24 * math.sqrt(24.0), 0.008, 0.18)

        for m_i in range(6):
            ema[m_i] = EMA_ALPHAS[m_i] * ct + (1.0 - EMA_ALPHAS[m_i]) * ema[m_i]

        raw_ofi = (2.0 * (bqt / qt) - 1.0) if qt > 0.0 else 0.0
        ofi_ewm24 = (2.0 / 25.0) * raw_ofi + (1.0 - 2.0 / 25.0) * ofi_ewm24
        ofi_ewm72 = (2.0 / 73.0) * raw_ofi + (1.0 - 2.0 / 73.0) * ofi_ewm72
        ann_fr_cur = ann_fr_list[t]
        fr_ewm48 = (2.0 / 49.0) * ann_fr_cur + (1.0 - 2.0 / 49.0) * fr_ewm48

        prev_c_bar = prev_c
        prev_c = ct

        if valid_bars < 36:
            continue

        # Weekend-safe Yang-Zhang 24h Volatility (48h + 168h floor)
        yz_vals = [math.nan, math.nan]
        for wi, win in enumerate((48, 168)):
            s0 = max(1, t - win + 1)
            cnt = 0
            su = su2 = scv = sc2 = srs = 0.0
            for k in range(s0, t + 1):
                if v_ok[k]:
                    cnt += 1
                    uk = u_a[k]
                    ck = co_a[k]
                    su += uk
                    su2 += uk * uk
                    scv += ck
                    sc2 += ck * ck
                    srs += rs_a[k]
            if cnt >= 12:
                mu = su / cnt
                mc = scv / cnt
                vu = max(0.0, (su2 - cnt * mu * mu) / (cnt - 1))
                vc = max(0.0, (sc2 - cnt * mc * mc) / (cnt - 1))
                ky = 0.34 / (1.34 + float(cnt + 1) / float(cnt - 1))
                yz_vals[wi] = max(vu + ky * vc + (1.0 - ky) * (srs / cnt), 1e-8)

        if not math.isnan(yz_vals[0]):
            r2 = TR_EQUIV_MULT * math.sqrt(24.0 * yz_vals[0])
            r7 = TR_EQUIV_MULT * math.sqrt(24.0 * yz_vals[1]) if not math.isnan(yz_vals[1]) else r2
            reff = max(0.50 * r2 + 0.50 * r7, 0.78 * r7)
            r_yz_cur = _clip(reff, 0.008, 0.18)
        else:
            r_yz_cur = r_tr_val

        r24 = r_yz_cur
        ann_vol = max((r24 / TR_EQUIV_MULT) * math.sqrt(365.25), 0.15)
        atr_px = r24 * ct
        ext_atr_cur = (ct - ema[1]) / max(atr_px, 1e-9)
        if ts + HOUR >= end - 48 * HOUR:
            ext_by_close[ts + HOUR] = ext_atr_cur

        # Multi-scale SuperTrend (2.0, 2.8, 3.5)
        hl2 = 0.5 * (ht + lt)
        for s_i, mult in enumerate(ST_MULTS):
            bu = hl2 + mult * atr_px
            bl = hl2 - mult * atr_px
            if bu < st_up[s_i] or prev_c_bar > st_up[s_i]:
                st_up[s_i] = bu
            if bl > st_dn[s_i] or prev_c_bar < st_dn[s_i]:
                st_dn[s_i] = bl
            if st_dir[s_i] > 0.0:
                if ct < st_dn[s_i]:
                    st_dir[s_i] = -1.0
            else:
                if ct > st_up[s_i]:
                    st_dir[s_i] = 1.0
        st_sum = 0.35 * st_dir[0] + 0.30 * st_dir[1] + 0.35 * st_dir[2]
        if st_dir[0] != st_dir[2]:
            st_sum *= 0.45
        st_score_cur = st_sum

        if t == t_count - 1:
            d_std = max(ct * (r24 / TR_EQUIV_MULT), ct * 0.005)
            e1 = _clip((ema[0] - ema[2]) / (d_std * 1.15), -2.0, 2.0)
            e2 = _clip((ema[1] - ema[3]) / (d_std * 1.60), -2.0, 2.0)
            e3 = _clip((ema[2] - ema[4]) / (d_std * 2.25), -2.0, 2.0)
            e4 = _clip((ema[3] - ema[5]) / (d_std * 3.10), -2.0, 2.0)
            ewmac_cur = math.tanh((0.25 * e1 + 0.30 * e2 + 0.25 * e3 + 0.20 * e4) * 0.85)

            ts_n = ts_d = 0.0
            for dw, ww in ((72, 0.25), (168, 0.30), (336, 0.25), (720, 0.20)):
                if t >= dw and valid_bars >= dw // 2:
                    rd = lc - log_c[t - dw]
                    vd = max(ann_vol * math.sqrt((dw / 24.0) / 365.25), 0.015)
                    ts_n += ww * math.tanh(rd / (1.20 * vd))
                    ts_d += ww
            tsmom_cur = (ts_n / ts_d) if ts_d > 0.0 else 0.0

            if t >= 72:
                q7 = q1 = 0.0
                qc = q1c = 0
                for k in range(max(0, t - 167), t + 1):
                    if v_ok[k] and q_a[k] > 0.0:
                        q7 += q_a[k]
                        qc += 1
                for k in range(max(0, t - 23), t + 1):
                    if v_ok[k] and q_a[k] > 0.0:
                        q1 += q_a[k]
                        q1c += 1
                vr = ((q1 / max(q1c, 1)) / max(q7 / max(qc, 1), 1.0)) if qc >= 24 else 1.0
                vol_boost = _clip(0.70 + 0.35 * vr, 0.70, 1.35)
                ofi_cur = _clip(math.tanh((0.55 * ofi_ewm24 + 0.45 * ofi_ewm72) * 7.0) * vol_boost, -1.0, 1.0)

            carry_net_cur = _clip(-fr_ewm48 / ann_vol, -1.5, 1.5)

            if t >= 167:
                dn_sq = up_sq = 0.0
                c_sv = 0
                for k in range(t - 167, t + 1):
                    if v_ok[k]:
                        rk = r_a[k]
                        if rk < 0.0:
                            dn_sq += rk * rk
                        elif rk > 0.0:
                            up_sq += rk * rk
                        c_sv += 1
                if c_sv >= 48:
                    sd_dn = TR_EQUIV_MULT * math.sqrt(max(2.0 * (dn_sq / c_sv) * 24.0, 1e-8))
                    sd_up = TR_EQUIV_MULT * math.sqrt(max(2.0 * (up_sq / c_sv) * 24.0, 1e-8))
                    r_down_cur = _clip(0.65 * sd_dn + 0.35 * r24, 0.008, 0.18)
                    r_up_cur = _clip(0.65 * sd_up + 0.35 * r24, 0.008, 0.18)
                else:
                    r_down_cur = r_up_cur = r24
            else:
                r_down_cur = r_up_cur = r24

    if valid_bars < MIN_HOURLY_BARS or last_close <= 0.0:
        return None

    return {
        "symbol": symbol,
        "close": last_close,
        "r_yz": r_yz_cur,
        "r_down": r_down_cur,
        "r_up": r_up_cur,
        "st_score": st_score_cur,
        "ewmac": ewmac_cur,
        "tsmom": tsmom_cur,
        "ofi": ofi_cur,
        "carry_net": carry_net_cur,
        "ann_fr": ann_fr_cur,
        "ext_atr": ext_atr_cur,
        "ext_by_close": ext_by_close,
        "z_ret": z_map,
    }


def latest_closed_ext_atr_map(hourly_rows: list[dict], end: int) -> dict[int, float]:
    """Compute causal `(bar_close_ms -> ext_atr)` over the latest 48h of closed 1h bars for climax tightening."""
    bars = _parse_hourly_bars(hourly_rows, end)
    if len(bars) < 48:
        return {}
    t_count = len(bars)
    u_a = [0.0] * t_count
    co_a = [0.0] * t_count
    rs_a = [0.0] * t_count
    v_ok = [False] * t_count
    ema48 = 0.0
    tr_ewm24 = 0.02
    prev_c = 0.0
    inited = False
    valid_bars = 0
    ext_cur = 0.0
    out: dict[int, float] = {}

    for t in range(t_count):
        ts, ot, ht, lt, ct, _vt, qt, _bqt = bars[t]
        is_valid = qt > 0.0 and ct > 0.0 and ot > 0.0
        v_ok[t] = is_valid
        if not is_valid:
            if valid_bars >= 36 and ts + HOUR >= end - 48 * HOUR:
                out[ts + HOUR] = ext_cur
            continue
        valid_bars += 1
        if not inited:
            inited = True
            prev_c = ct
            ema48 = ct
            tr_ewm24 = max((ht - lt) / ct, 0.008)
            continue
        u_a[t] = _clip(math.log(ot / prev_c), -0.20, 0.20)
        co_a[t] = math.log(ct / ot)
        hi_m = max(ht, ct, ot)
        lo_m = min(lt, ct, ot)
        rs_a[t] = max(0.0, math.log(hi_m / ct) * math.log(hi_m / ot) + math.log(lo_m / ct) * math.log(lo_m / ot))
        tr_frac = max(ht - lt, abs(ht - prev_c), abs(lt - prev_c)) / prev_c
        tr_ewm24 = (2.0 / 49.0) * tr_frac + (1.0 - 2.0 / 49.0) * tr_ewm24
        r_tr_val = _clip(tr_ewm24 * math.sqrt(24.0), 0.008, 0.18)
        ema48 = EMA_ALPHAS[1] * ct + (1.0 - EMA_ALPHAS[1]) * ema48
        prev_c = ct
        if valid_bars < 36:
            continue
        if ts + HOUR < end - 48 * HOUR:
            continue
        yz_vals = [math.nan, math.nan]
        for wi, win in enumerate((48, 168)):
            s0 = max(1, t - win + 1)
            cnt = 0
            su = su2 = scv = sc2 = srs = 0.0
            for k in range(s0, t + 1):
                if v_ok[k]:
                    cnt += 1
                    uk = u_a[k]
                    ck = co_a[k]
                    su += uk
                    su2 += uk * uk
                    scv += ck
                    sc2 += ck * ck
                    srs += rs_a[k]
            if cnt >= 12:
                mu = su / cnt
                mc = scv / cnt
                vu = max(0.0, (su2 - cnt * mu * mu) / (cnt - 1))
                vc = max(0.0, (sc2 - cnt * mc * mc) / (cnt - 1))
                ky = 0.34 / (1.34 + float(cnt + 1) / float(cnt - 1))
                yz_vals[wi] = max(vu + ky * vc + (1.0 - ky) * (srs / cnt), 1e-8)
        if not math.isnan(yz_vals[0]):
            r2 = TR_EQUIV_MULT * math.sqrt(24.0 * yz_vals[0])
            r7 = TR_EQUIV_MULT * math.sqrt(24.0 * yz_vals[1]) if not math.isnan(yz_vals[1]) else r2
            r24 = _clip(max(0.50 * r2 + 0.50 * r7, 0.78 * r7), 0.008, 0.18)
        else:
            r24 = r_tr_val
        ext_cur = (ct - ema48) / max(r24 * ct, 1e-9)
        out[ts + HOUR] = ext_cur
    return out


def _ext_atr_at(ext_map: dict[int, float], ts_ms: int, fallback: float) -> float:
    """Lookup latest causal closed hourly `ext_atr` with `bar_close <= ts_ms`."""
    if not ext_map:
        return fallback
    hour_close = (ts_ms // HOUR) * HOUR
    if hour_close in ext_map:
        return ext_map[hour_close]
    older = [h for h in ext_map if h <= ts_ms]
    return ext_map[max(older)] if older else fallback


def sleeve_score(feat: dict, spec: SleeveSpec) -> tuple[float, float]:
    """Compute `(entry_score, hold_score)` for one asset under `spec`."""
    raw = (
        spec.w_tsmom * feat["tsmom"]
        + spec.w_ewmac * feat["ewmac"]
        + spec.w_ofi * feat["ofi"]
        + spec.w_carry_net * feat["carry_net"]
        + spec.w_supertrend * feat["st_score"]
    )
    if raw < 0.0:
        raw *= spec.asymmetric_short_mult
    hold_s = _clip(raw, -1.5, 1.5)
    entry_s = hold_s
    # Hard adverse funding drag gate blocks NEW entries only (never blocks exits)
    if spec.max_funding_drag > 0.0:
        if entry_s > 0.0 and feat["ann_fr"] > spec.max_funding_drag:
            entry_s = 0.0
        elif entry_s < 0.0 and -feat["ann_fr"] > spec.max_funding_drag:
            entry_s = 0.0
    return entry_s, hold_s


def select_sleeve_targets(
    feats: dict[str, dict],
    spec: SleeveSpec,
    incumbents: dict[str, int],
    *,
    blocked_new: set[str],
    drawdown: float,
    frozen_clusters: dict[int, int] | None = None,
    frozen_gross_weight: float = 0.0,
    held_distances: dict | None = None,
    portfolio_drawdown: float | None = None,
    max_picks: int | None = None,
) -> tuple[dict[str, float], dict[str, dict]]:
    """Select Top-K targets & strictly <= 1.00x unleveraged weights for one sleeve (exact research parity)."""
    scores: dict[str, tuple[float, float]] = {}
    for sym, f in feats.items():
        if sym not in RESEARCH_FILL_ORDER:
            continue
        scores[sym] = sleeve_score(f, spec)

    ranked: list[tuple[float, str, int, float]] = []
    for sym, (entry_s, hold_s) in scores.items():
        f = feats[sym]
        ex = float(f["ext_atr"])
        inc_side = incumbents.get(sym, 0)
        if inc_side != 0:
            aligned_h = inc_side * hold_s
            if aligned_h >= spec.hold_th:
                ranked.append((aligned_h + spec.incumbent_bonus, sym, inc_side, max(0.15, aligned_h)))
                continue
            if sym in blocked_new or abs(entry_s) < spec.entry_th:
                continue
            opp_side = 1 if entry_s > 0.0 else -1
            if opp_side == inc_side:
                continue
            if (opp_side > 0 and ex > spec.max_ext_atr) or (opp_side < 0 and ex < -spec.max_ext_atr):
                continue
            ranked.append((abs(entry_s), sym, opp_side, abs(entry_s)))
            continue

        if sym in blocked_new or abs(entry_s) < spec.entry_th:
            continue
        side = 1 if entry_s > 0.0 else -1
        if (side > 0 and ex > spec.max_ext_atr) or (side < 0 and ex < -spec.max_ext_atr):
            continue
        ranked.append((abs(entry_s), sym, side, abs(entry_s)))

    ranked.sort(key=lambda item: (-item[0], RESEARCH_FILL_ORDER.index(item[1])))

    limit_k = spec.top_k if max_picks is None else max(0, min(spec.top_k, max_picks))
    cl_used = dict(frozen_clusters or {})
    selected: list[tuple[str, int, float]] = []
    for _, sym, side, cand_abs in ranked:
        if len(selected) >= limit_k:
            break
        cid = SYMBOL_CLUSTER.get(sym, 9)
        if cl_used.get(cid, 0) >= spec.cluster_cap:
            continue
        selected.append((sym, side, cand_abs))
        cl_used[cid] = cl_used.get(cid, 0) + 1

    audit = {
        sym: {
            "entry": round(scores[sym][0], 4),
            "hold": round(scores[sym][1], 4),
            "r_yz": round(feats[sym]["r_yz"], 4),
            "r_down": round(feats[sym]["r_down"], 4),
            "r_up": round(feats[sym]["r_up"], 4),
            "ann_fr": round(feats[sym]["ann_fr"], 4),
            "ext_atr": round(feats[sym]["ext_atr"], 3),
        }
        for sym in scores
    }

    if not selected:
        return {}, audit

    # Exact research inverse-vol conviction risk parity + scale-invariant realized correlation multiplier
    raw_weights: list[float] = []
    ann_vols: list[float] = []
    for sym, side, cand_abs in selected:
        f = feats[sym]
        r24 = (f["r_down"] if side > 0 else f["r_up"]) if spec.use_semi_vol else f["r_yz"]
        r24 = max(0.008, float(r24))
        ann_v = max((r24 / TR_EQUIV_MULT) * math.sqrt(365.25), 0.14)
        conv = _clip(cand_abs / max(spec.entry_th * 1.45, 0.25), 0.55, 1.35)
        ann_vols.append(ann_v)
        raw_weights.append(conv / ann_v)

    corr_mult = _realized_corr_mult(feats, selected, raw_weights, spec.cov_shrinkage)
    peer_spec = BETA_SPEC if spec == ALPHA_SPEC else ALPHA_SPEC
    for sym, side, score in selected:
        f = feats[sym]
        r = (f["r_down"] if side > 0 else f["r_up"]) if spec.use_semi_vol else f["r_yz"]
        audit[sym]["leverage"] = flexible_leverage(
            sym, (held_distances or {}).get((sym, side), spec.sl_r * max(.008, r)), score=score, threshold=spec.entry_th,
            aligned=side * sleeve_score(f, peer_spec)[1], correlation=corr_mult,
            extension=f["ext_atr"], max_ext=spec.max_ext_atr,
            drawdown=drawdown if portfolio_drawdown is None else portfolio_drawdown, **leverage_parameters(DUAL_ALPHA_BETA),
        )
    s_c2 = sum((w * av) ** 2 for w, av in zip(raw_weights, ann_vols, strict=True))
    raw_port_vol = math.sqrt(max(s_c2, 1e-8)) * corr_mult

    # Smooth portfolio DD deleveraging (Engine Beta only; Engine Alpha dd_start=0)
    eff_tv = spec.target_port_vol
    if spec.dd_start > 0.0 and spec.dd_full > spec.dd_start and drawdown > spec.dd_start:
        frac = min(1.0, (drawdown - spec.dd_start) / (spec.dd_full - spec.dd_start))
        eff_tv *= 1.0 - frac * (1.0 - spec.dd_min_scale)

    k_scale = eff_tv / max(raw_port_vol, 1e-6)
    capped_w = [min(spec.max_slot_lev, w * k_scale) for w in raw_weights]
    tot_w = sum(capped_w)
    avail_gross = max(0.0, spec.max_gross_lev - max(0.0, frozen_gross_weight))
    if tot_w > avail_gross and tot_w > 1e-9:
        g_fac = avail_gross / tot_w
        capped_w = [w * g_fac for w in capped_w]

    signed_w = {sym: side * w for (sym, side, _), w in zip(selected, capped_w, strict=True)}
    return signed_w, audit


def _init_sleeve_state(initial_cap: Decimal) -> dict:
    return {
        "initial_cap": str(initial_cap),
        "realized": "0",
        "peak_equity": str(initial_cap),
        "decision": 0,
        "positions": {},
        "cooldowns": {},
        "pending_funding": [],
    }


def _migrate_pos_state(pos: dict, now: int) -> dict:
    """Upgrade legacy position dicts to separate 1m-bar vs 5s-live fields and floored-minute funding."""
    out = dict(pos)
    opened = int(out.get("opened", 0))
    peak_bar = int(out.get("peak_bar", _floor_min(opened)))
    stop_s = str(out.get("stop_px", out.get("bar_stop_px", "0")))
    peak_s = str(out.get("peak_px", out.get("bar_peak_px", out.get("entry", "0"))))
    stage_i = int(out.get("stage", out.get("bar_stage", 0)))
    out.setdefault("bar_stop_px", stop_s)
    out.setdefault("bar_peak_px", peak_s)
    out.setdefault("bar_stage", stage_i)
    out.setdefault("live_stop_px", stop_s)
    out.setdefault("live_peak_px", peak_s)
    out.setdefault("live_stage", stage_i)
    out.setdefault("live_quote_time", max(opened, peak_bar + MINUTE - 1))
    if "last_funding_min" not in out:
        if "last_funding_ts" in out:
            out["last_funding_min"] = _floor_min(int(out["last_funding_ts"]))
        else:
            out["last_funding_min"] = _floor_min(now)
    out.setdefault("last_funding_ts", out["last_funding_min"])
    out.setdefault("ext_atr_hour", 0)
    return out


def _tighter_stop(a: Decimal, b: Decimal, side: int) -> Decimal:
    return max(a, b) if side > 0 else min(a, b)


def _sleeve_equity(s_state: dict, valid_quotes: dict[str, dict]) -> Decimal:
    eq = D(s_state["initial_cap"]) + D(s_state["realized"])
    for sym, pos in s_state["positions"].items():
        q = valid_quotes.get(sym)
        m_px = D(q["price"]) if q is not None else D(pos["mark_px"])
        eq += D(pos["qty"]) * (m_px - D(pos["entry"]))
    return eq


def _update_stop_from_peak(
    side: int,
    entry: Decimal,
    peak_px: Decimal,
    r_px: Decimal,
    ext_val: float,
    spec: SleeveSpec,
    cur_stop: Decimal,
    cur_stage: int,
) -> tuple[Decimal, int]:
    if r_px <= 0:
        return cur_stop, cur_stage
    gain_r = float((peak_px - entry) / r_px) if side > 0 else float((entry - peak_px) / r_px)
    stop = cur_stop
    stage = cur_stage
    partial = partial_price(DUAL_ALPHA_BETA, side, entry, r_px, peak_px)
    if partial:
        stop = _tighter_stop(stop, partial[1], side)
        stage = max(stage, 1)
    if gain_r >= spec.t1_trig_r:
        lock_stop = entry + D(side) * D(str(spec.t1_lock_r)) * r_px
        stop = _tighter_stop(stop, lock_stop, side)
        stage = max(stage, 1)
    if gain_r >= spec.t2_trig_r:
        climax = (ext_val >= spec.climax_ext) if side > 0 else (ext_val <= -spec.climax_ext)
        trail_mult = spec.trail_r * (0.70 if climax else 1.00)
        trail_stop = peak_px - D(side) * D(str(trail_mult)) * r_px
        stop = _tighter_stop(stop, trail_stop, side)
        stage = max(stage, 2)
    return stop, stage


def _parse_closed_1m_bars(snap: dict) -> list[tuple[int, float, float, float, float, float, float]]:
    out = []
    for raw_bar in snap.get("bars") or []:
        if not isinstance(raw_bar, dict) or raw_bar.get("closed") is not True:
            continue
        parsed = fa.parse_candle(raw_bar)
        if parsed is not None:
            out.append(parsed)
    out.sort(key=lambda b: b[0])
    return out


def _current_minute_bar(snap: dict, cur_min: int) -> tuple[int, float, float, float, float, float, float] | None:
    """Return parsed current-minute bar (forming or closed) at `cur_min`, or None."""
    cand = snap.get("current_bar")
    if isinstance(cand, dict) and cand.get("timestamp") == cur_min:
        parsed = fa.parse_candle(cand)
        if parsed is not None:
            return parsed
    for raw_bar in reversed(snap.get("bars") or []):
        if isinstance(raw_bar, dict) and raw_bar.get("timestamp") == cur_min:
            parsed = fa.parse_candle(raw_bar)
            if parsed is not None:
                return parsed
    return None


def _is_symbol_actively_trading(snap: dict, now: int) -> bool:
    """Require the current minute `cur_min` itself to show real traded turnover > 0."""
    cur_min = _floor_min(now)
    bar = _current_minute_bar(snap, cur_min)
    return bar is not None and bar[6] > 0.0 and bar[1] > 0.0 and bar[4] > 0.0


def _boundary_traded_open(
    snap: dict,
    closed_bars: list[tuple[int, float, float, float, float, float, float]],
    boundary_ms: int,
    now: int,
) -> Decimal | None:
    """Return open price of the traded 1m bar at `boundary_ms` (closed bar, or active forming bar if inside `boundary_ms`)."""
    for bts, bo, _bh, _blo, bc, _bv, bq in closed_bars:
        if bts == boundary_ms:
            if bq > 0.0 and bo > 0.0 and bc > 0.0:
                return D(bo)
            return None
    if _floor_min(now) == boundary_ms:
        cur = _current_minute_bar(snap, boundary_ms)
        if cur is not None and cur[6] > 0.0 and cur[1] > 0.0 and cur[4] > 0.0:
            return D(cur[1])
    return None


def _bar_close_near(
    closed_bars: list[tuple[int, float, float, float, float, float, float]],
    ts_ms: int,
) -> Decimal | None:
    minute_slot = _floor_min(ts_ms)
    best = None
    for bts, _bo, _bh, _blo, bc, _bv, bq in closed_bars:
        if bts <= minute_slot and bc > 0.0 and bq > 0.0:
            best = D(bc)
    return best


def _funding_events_in_window(
    funding_rows: list[dict],
    start_min: int,
    cutoff_min: int,
) -> list[tuple[int, int, float, float | None]]:
    """Return `(floored_min, raw_ts, rate, mark_price)` sorted chronologically for `start_min < f_min <= cutoff_min`."""
    by_min: dict[int, tuple[int, float, float | None]] = {}
    for row in funding_rows:
        try:
            ts = int(row["timestamp"])
            rate = float(row["rate"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(rate):
            continue
        f_min = _floor_min(ts)
        if f_min <= start_min or f_min > cutoff_min:
            continue
        raw_mp = row.get("mark_price")
        mp = float(raw_mp) if raw_mp is not None and math.isfinite(float(raw_mp)) and float(raw_mp) > 0.0 else None
        prev = by_min.get(f_min)
        if prev is None or ts >= prev[0]:
            by_min[f_min] = (ts, rate, mp)
    return [(fm, *by_min[fm]) for fm in sorted(by_min)]


def _settle_funding_up_to(
    s_state: dict,
    pos: dict,
    funding_rows: list[dict],
    closed_bars: list[tuple[int, float, float, float, float, float, float]],
    cutoff_min: int,
    account,
    symbol: str | None = None,
) -> Decimal:
    """Idempotently settle funding events with `last_funding_min < floor_min(ts) <= cutoff_min`."""
    last_min = int(pos.get("last_funding_min", _floor_min(int(pos.get("last_funding_ts", pos["opened"])))))
    qty = D(pos["qty"])
    if qty == 0 or not funding_rows or cutoff_min <= last_min:
        return D(0)

    total_fpnl = D(0)
    for f_min, raw_ts, rate, raw_mp in _funding_events_in_window(funding_rows, last_min, cutoff_min):
        if raw_mp is not None:
            mp = D(str(raw_mp))
        else:
            near_c = _bar_close_near(closed_bars, raw_ts)
            mp = near_c if near_c is not None else D(pos["mark_px"])
        fpnl = -qty * mp * D(str(rate))
        s_state["realized"] = str(D(s_state["realized"]) + fpnl)
        account.realized += fpnl
        if symbol and "_funding_events" in s_state:
            s_state["_funding_events"].append((symbol, raw_ts, qty, -fpnl))
        total_fpnl += fpnl
        last_min = f_min
        pos["last_funding_ts"] = raw_ts
    pos["last_funding_min"] = last_min
    return total_fpnl


def _record_pending_funding_claim(
    s_state: dict,
    sym: str,
    qty: Decimal,
    start_min: int,
    end_min: int,
    fallback_px: Decimal,
    close_ms: int,
) -> None:
    """Track unpaid funding window for a closed position in case Binance publishes funding late."""
    if qty == 0 or end_min <= start_min:
        return
    claims = list(s_state.get("pending_funding") or [])
    claims.append({
        "sym": sym,
        "qty": str(qty),
        "start_min": int(start_min),
        "end_min": int(end_min),
        "fallback_px": str(fallback_px),
        "expires": int(close_ms + 2 * HOUR),
    })
    s_state["pending_funding"] = claims[-64:]


def _is_proven_closed_at_boundary(
    snap: dict,
    closed_bars: list[tuple[int, float, float, float, float, float, float]],
    end_s: int,
    now: int,
) -> bool:
    """True only when explicit market evidence proves `end_s` is untraded/closed (never masks missing data)."""
    for bts, _bo, _bh, _blo, _bc, _bv, bq in closed_bars:
        if bts == end_s:
            return bq <= 0.0
    if _floor_min(now) == end_s:
        cur = _current_minute_bar(snap, end_s)
        if cur is not None and cur[6] <= 0.0:
            # Confirm prior closed hour was also zero-turnover before declaring market closed mid-minute.
            for h_row in reversed(snap.get("hourly") or []):
                if int(h_row.get("timestamp", 0) or 0) == end_s - HOUR:
                    return float(h_row.get("turnover", 0.0) or 0.0) <= 0.0
    return False


def _settle_pending_funding_claims(
    s_state: dict,
    snapshots: dict[str, dict],
    now: int,
    account,
) -> None:
    """Idempotently settle delayed funding for recently closed positions across ticks/restarts.

    Never drops an unsettled claim due to `expires` until a cache fetch covering `end_min` has succeeded
    (bounded by 14d retention), preventing lost funding after >2h restarts with a cold cache.
    """
    claims = s_state.get("pending_funding")
    if not claims:
        return
    remaining = []
    for raw_c in claims:
        sym = raw_c["sym"]
        qty = D(raw_c["qty"])
        start_min = int(raw_c["start_min"])
        end_min = int(raw_c["end_min"])
        expires = int(raw_c["expires"])
        snap = snapshots.get(sym) or {}
        funding_rows = snap.get("funding_history") or []
        closed_bars = _parse_closed_1m_bars(snap) if funding_rows else []
        for f_min, raw_ts, rate, raw_mp in _funding_events_in_window(funding_rows, start_min, end_min):
            if raw_mp is not None:
                mp = D(str(raw_mp))
            else:
                near_c = _bar_close_near(closed_bars, raw_ts)
                mp = near_c if near_c is not None else D(raw_c["fallback_px"])
            fpnl = -qty * mp * D(str(rate))
            s_state["realized"] = str(D(s_state["realized"]) + fpnl)
            account.realized += fpnl
            if "_funding_events" in s_state:
                s_state["_funding_events"].append((sym, raw_ts, qty, -fpnl))
            start_min = f_min
        if start_min < end_min and now <= end_min + 14 * DAY:
            synced_at = snap.get("hourly_synced_at")
            latest_f_min = max((_floor_min(int(r["timestamp"])) for r in funding_rows if "timestamp" in r), default=0)
            covered_by_fetch = (
                (synced_at is not None and int(synced_at) >= end_min + MINUTE)
                or latest_f_min >= end_min
            )
            if (not covered_by_fetch) or (now <= expires):
                remaining.append({**raw_c, "start_min": start_min})
    s_state["pending_funding"] = remaining


def _advance_sleeve_stops_and_funding(
    s_state: dict,
    spec: SleeveSpec,
    snapshots: dict[str, dict],
    valid_quotes: dict[str, dict],
    ext_maps: dict[str, dict[int, float]],
    now: int,
    account,
    *,
    max_bar_ts: int | None = None,
    allow_live: bool = True,
    funding_cutoff_min: int | None = None,
) -> list[FillEvent]:
    """Advance causal funding, closed 1m start-of-minute stops, and forward-only 5s protection."""
    fills: list[FillEvent] = []
    positions = s_state["positions"]
    cooldowns = s_state["cooldowns"]
    cur_min = _floor_min(now)
    f_cutoff = cur_min if funding_cutoff_min is None else funding_cutoff_min
    cd_cutoff = now if allow_live else ((max_bar_ts + MINUTE) if max_bar_ts is not None else now)
    for sym in [k for k, unlock in cooldowns.items() if int(unlock) <= cd_cutoff]:
        cooldowns.pop(sym, None)

    for sym in sorted(list(positions.keys())):
        pos = _migrate_pos_state(positions[sym], now)
        positions[sym] = pos
        qty = D(pos["qty"])
        if qty == 0:
            positions.pop(sym, None)
            continue
        side = 1 if qty > 0 else -1
        entry = D(pos["entry"])
        r_px = D(pos["r_px"])
        bar_peak = D(pos["bar_peak_px"])
        bar_stop = D(pos["bar_stop_px"])
        bar_stage = int(pos["bar_stage"])
        live_peak = D(pos["live_peak_px"])
        live_stop = D(pos["live_stop_px"])
        live_stage = int(pos["live_stage"])
        live_q_ts = int(pos["live_quote_time"])
        opened = int(pos["opened"])
        opened_min = _floor_min(opened)
        peak_bar = int(pos.get("peak_bar", opened_min))
        ext_fallback = float(pos.get("ext_atr", 0.0) or 0.0)

        snap = snapshots.get(sym) or {}
        closed_bars = _parse_closed_1m_bars(snap)
        funding_rows = snap.get("funding_history") or []
        ext_map = ext_maps.get(sym) or {}

        latest_ext = _ext_atr_at(ext_map, now if allow_live else cd_cutoff, ext_fallback)
        pos["ext_atr"] = round(latest_ext, 4)

        hit_reason = None
        hit_raw_px = None
        hit_time = now
        hit_quote_time = now

        def take_partial(peak, stamp):
            nonlocal qty
            result = partial_price(DUAL_ALPHA_BETA, side, entry, r_px, peak)
            if not result or pos.get("tp1_done"):
                return
            price, _ = result
            fraction = D(TP_FRACTION)
            part = qty * fraction
            price = exec_price_with_slip(price, -side)
            fee = abs(part) * price * fee_rate_for(sym)
            _record_pending_funding_claim(
                s_state, sym, part, int(pos.get("last_funding_min", opened_min)), _floor_min(stamp), price, stamp
            )
            s_state["realized"] = str(D(s_state["realized"]) + part * (price - entry) - fee)
            qty -= part
            pos.update(tp1_done=True, tp1_time=now, flex_units=str(_flex_units(pos) * (1 - fraction)), qty=str(qty))
            fills.append(
                FillEvent(
                    sleeve=spec.key,
                    symbol=sym,
                    dq=-part,
                    exec_price=price,
                    fee=fee,
                    reason="PARTIAL_TP1",
                    event_time=stamp,
                    quote_time=stamp,
                )
            )

        # 1) Replay strictly closed 1m bars after `peak_bar` up to `max_bar_ts` using start-of-minute `bar_stop`.
        for bts, bo, bh, blo, bc, _bv, bq in closed_bars:
            if max_bar_ts is not None and bts > max_bar_ts:
                break
            if bts <= peak_bar or bts < opened_min:
                continue
            _settle_funding_up_to(s_state, pos, funding_rows, closed_bars, min(bts, f_cutoff), account, sym)
            if bq <= 0.0 or bc <= 0.0 or bo <= 0.0:
                peak_bar = bts
                continue

            if side > 0 and D(blo) <= bar_stop:
                hit_reason = "RATCHET_TRAIL" if bar_stage >= 2 else ("RATCHET_LOCK" if bar_stage == 1 else "INITIAL_STOP")
                hit_raw_px = min(D(bo), bar_stop)
                hit_time = bts + MINUTE - 1
                hit_quote_time = hit_time
                break
            if side < 0 and D(bh) >= bar_stop:
                hit_reason = "RATCHET_TRAIL" if bar_stage >= 2 else ("RATCHET_LOCK" if bar_stage == 1 else "INITIAL_STOP")
                hit_raw_px = max(D(bo), bar_stop)
                hit_time = bts + MINUTE - 1
                hit_quote_time = hit_time
                break

            if side > 0 and D(bh) > bar_peak:
                bar_peak = D(bh)
            elif side < 0 and D(blo) < bar_peak:
                bar_peak = D(blo)
            take_partial(bar_peak, bts + MINUTE - 1)
            bar_ext = _ext_atr_at(ext_map, bts, latest_ext)
            bar_stop, bar_stage = _update_stop_from_peak(
                side, entry, bar_peak, r_px, bar_ext, spec, bar_stop, bar_stage,
            )
            peak_bar = bts
            pos["mark_px"] = str(D(bc))
            if (side > 0 and bar_peak > live_peak) or (side < 0 and bar_peak < live_peak):
                live_peak = bar_peak
            live_stop = _tighter_stop(live_stop, bar_stop, side)
            live_stage = max(live_stage, bar_stage)
            live_q_ts = max(live_q_ts, bts + MINUTE - 1)

        # 2) Settle funding up to `f_cutoff`; optionally run forward-only 5s live protection on active current minute.
        if hit_reason is None:
            _settle_funding_up_to(s_state, pos, funding_rows, closed_bars, f_cutoff, account, sym)
            if allow_live:
                q = valid_quotes.get(sym)
                if q is not None:
                    q_ts = int(q["timestamp"])
                    m_px = D(q["price"])
                    pos["mark_px"] = str(m_px)
                    if q_ts > live_q_ts and q_ts >= max(opened, cur_min) and _is_symbol_actively_trading(snap, now):
                        if (side > 0 and m_px <= live_stop) or (side < 0 and m_px >= live_stop):
                            hit_reason = (
                                "RATCHET_TRAIL" if live_stage >= 2
                                else ("RATCHET_LOCK" if live_stage == 1 else "INITIAL_STOP")
                            )
                            hit_raw_px = m_px
                            hit_time = now
                            hit_quote_time = q_ts
                        else:
                            if (side > 0 and m_px > live_peak) or (side < 0 and m_px < live_peak):
                                live_peak = m_px
                            take_partial(live_peak, q_ts)
                            live_stop, live_stage = _update_stop_from_peak(
                                side, entry, live_peak, r_px, latest_ext, spec, live_stop, live_stage,
                            )
                            live_q_ts = q_ts

        if hit_reason is not None and hit_raw_px is not None:
            close_side = -side
            exec_p = exec_price_with_slip(hit_raw_px, close_side)
            fee = abs(qty) * exec_p * fee_rate_for(sym)
            pnl = qty * (exec_p - entry) - fee
            s_state["realized"] = str(D(s_state["realized"]) + pnl)
            _record_pending_funding_claim(
                s_state,
                sym,
                qty,
                int(pos.get("last_funding_min", opened_min)),
                _floor_min(hit_time),
                hit_raw_px,
                hit_time,
            )
            positions.pop(sym, None)
            cooldowns[sym] = hit_time + spec.cooldown_hours * HOUR
            fills.append(FillEvent(
                sleeve=spec.key,
                symbol=sym,
                dq=-qty,
                exec_price=exec_p,
                fee=fee,
                reason=hit_reason,
                event_time=hit_time,
                quote_time=hit_quote_time,
            ))
        else:
            pos["bar_peak_px"] = str(bar_peak)
            pos["bar_stop_px"] = str(bar_stop)
            pos["bar_stage"] = bar_stage
            pos["live_peak_px"] = str(live_peak)
            pos["live_stop_px"] = str(live_stop)
            pos["live_stage"] = live_stage
            pos["live_quote_time"] = live_q_ts
            pos["peak_bar"] = peak_bar
            pos["peak_px"] = str(live_peak)
            pos["stop_px"] = str(_tighter_stop(bar_stop, live_stop, side))
            pos["stage"] = max(bar_stage, live_stage)

    return fills


def _net_protective_stop(sleeves: dict[str, dict], sym: str, net_side: int) -> str | None:
    """Conservative exchange protective stop for the netted one-way position."""
    stops: list[Decimal] = []
    for key in ("alpha", "beta"):
        pos = sleeves[key]["positions"].get(sym)
        if not pos:
            continue
        q = D(pos["qty"])
        if (q > 0 and net_side > 0) or (q < 0 and net_side < 0):
            stops.append(D(pos["stop_px"]))
    if not stops:
        return None
    chosen = min(stops) if net_side > 0 else max(stops)
    return str(chosen)


def _flex_units(pos):
    # Upgrade existing sleeve state at its last assigned setting.
    return D(pos.get("flex_units", D(pos["qty"]) * int(pos.get("leverage", 0))))


def _adjust_sleeve(sleeves, sleeve_key, symbol, mark, proposed, desired_margin_units, quotes):
    """Update one sleeve's signed gross units and the symbol-wide exchange setting atomically."""
    pos = sleeves[sleeve_key]["positions"][symbol]
    legs = [s["positions"][symbol] for s in sleeves.values() if symbol in s["positions"]]
    level = proposed
    for leg in legs:
        if leg is not pos and not _flex_units(leg):
            continue
        side = 1 if D(leg["qty"]) > 0 else -1
        if protected(leg):
            level = min(level, int(leg.get("leverage", 0)))
        level = min(level, holding_ceiling(side, mark, D(leg.get("flex_basis", leg["entry"])), D(leg["stop_px"]), SLIP_RATE))
    if level < 1:
        return
    # Binance sees the net position, while the model must fund the gross legs
    # of both sleeves even when they offset on the exchange.
    gross = margin = own_gross = own_margin = D(0)
    equity = sum(_sleeve_equity(s, quotes) for s in sleeves.values())
    own_equity = _sleeve_equity(sleeves[sleeve_key], quotes)
    if min(equity, own_equity) <= 0:
        return
    changing = False
    for key, sleeve in sleeves.items():
        for sym, leg in sleeve["positions"].items():
            units = _flex_units(leg)
            if not units:
                continue
            notional = abs(units) * D(quotes.get(sym, {}).get("price", leg["mark_px"]))
            existing = int(leg["leverage"])
            collateral = notional / (level if sym == symbol else existing)
            gross += notional
            margin += collateral
            if key == sleeve_key:
                own_gross += notional
                own_margin += collateral
            if sym == symbol and level != existing:
                changing = True
    cap = D(FLEX_GROSS_CAP[DUAL_ALPHA_BETA])
    budget = D(MARGIN_ROOM)
    if changing and (margin > budget * equity or gross > cap * equity):
        return
    current = _flex_units(pos)
    held = abs(current) * mark
    cost = SLIP_RATE + fee_rate_for(symbol) * (1 + SLIP_RATE)
    desired = abs(desired_margin_units) * level * mark
    for headroom, limit in ((cap * equity - gross, cap), ((budget * equity - margin) * level, budget * level),
                            (cap * own_equity - own_gross, cap), ((budget * own_equity - own_margin) * level, budget * level)):
        # The fill cost reduces the equity available to support its final notional.
        room = held + headroom / (1 + limit * cost if headroom >= 0 else 1 - limit * cost)
        desired = min(desired, max(D(0), room))
    side = 1 if D(pos["qty"]) > 0 else -1
    units = rebalance_quantity(current, side * desired / mark, mark, allow_increase=not protected(pos))
    if not current and not units:
        return
    delta = abs(units) * mark - held
    post_equity = equity - abs(delta) * cost
    if gross + delta > cap * post_equity + D("1e-12") or margin + delta / level > budget * post_equity + D("1e-12"):
        return
    basis = D(pos.get("flex_basis", pos["entry"]))
    pos["flex_basis"] = str(resized_basis(current, units, basis, mark * (1 + side * SLIP_RATE)))
    for leg in legs:
        leg.update(flex_units=str(units if leg is pos else _flex_units(leg)), leverage=level)


def flexible_sleeve_positions(sleeves):
    """Project signed gross contracts from both sleeves into one base-margin target per symbol."""
    positions = {}
    for symbol in RESEARCH_FILL_ORDER:
        legs = [s["positions"][symbol] for s in sleeves.values() if symbol in s["positions"]]
        units = sum((_flex_units(p) for p in legs), D(0))
        if units:
            active = [p for p in legs if _flex_units(p) * units > 0]
            level = int(active[0]["leverage"])
            stops = [D(p["stop_px"]) for p in active]
            positions[symbol] = (units / level, D(active[0]["mark_px"]), min(stops) if units > 0 else max(stops), level)
    return positions


def _net_stage(sleeves: dict[str, dict], sym: str, net_side: int) -> int:
    stages = []
    for key in ("alpha", "beta"):
        pos = sleeves[key]["positions"].get(sym)
        if not pos:
            continue
        q = D(pos["qty"])
        if (q > 0 and net_side > 0) or (q < 0 and net_side < 0):
            stages.append(int(pos.get("stage", 0)))
    return max(stages) if stages else 0


def _apply_fill_events_to_net_trades(
    session,
    account,
    open_trades: list[SimulationTrade],
    fill_events: list[FillEvent],
    sleeves: dict[str, dict],
    valid_quotes: dict[str, dict],
    now: int,
) -> None:
    """Replay every real sleeve FillEvent in chronological order onto the unified net `SimulationTrade` ledger.

    Preserves exact execution prices, slippage, fees, and per-event reasons with exact PnL conservation:
      `INITIAL_EQUITY + account.realized + floating == eq_alpha + eq_beta` at every tick!
    """
    by_sym: dict[str, SimulationTrade] = {t.symbol: t for t in open_trades if t.closed is None}

    # Replay each fill event sequentially (exact prices, fees, and reasons never overwritten!)
    for ev in fill_events:
        sym = ev.symbol
        dq = ev.dq
        if dq == 0:
            continue
        px = ev.exec_price
        fee = ev.fee
        cur_trade = by_sym.get(sym)
        cur_q = cur_trade.quantity if cur_trade is not None else D(0)
        new_q = cur_q + dq
        if abs(new_q) <= D("1e-12"):
            new_q = D(0)

        if cur_trade is None:
            # Pure open from flat
            account.realized -= fee
            net_side = 1 if new_q > 0 else -1
            prof = {
                "mark_price": str(px),
                "mark_time": ev.quote_time,
                "event_time": ev.event_time,
                "last_sleeve": ev.sleeve,
                "open_fee": str(fee),
            }
            stop_str = _net_protective_stop(sleeves, sym, net_side)
            if stop_str is not None:
                prof["stop_price"] = stop_str
            trade = SimulationTrade(
                strategy=account.strategy,
                symbol=sym,
                opened=now, performance={"version": RESEARCH_ROUND, "reason": ev.reason},
                entry=px,
                quantity=new_q,
                profile=prof,
                stage=_net_stage(sleeves, sym, net_side),
            )
            session.add(trade)
            by_sym[sym] = trade
            continue

        if (cur_q > 0 and dq > 0) or (cur_q < 0 and dq < 0):
            # Same-direction scale-in (e.g., second sleeve joined)
            account.realized -= fee
            new_entry = (abs(cur_q) * cur_trade.entry + abs(dq) * px) / abs(new_q)
            if cur_trade.performance:
                cur_trade.performance = {**cur_trade.performance, "scaled": True}
            cur_trade.entry = new_entry
            cur_trade.quantity = new_q
            prof = {**dict(cur_trade.profile or {}), "mark_price": str(px), "mark_time": ev.quote_time}
            cur_trade.profile = prof
            continue

        # Opposite-direction fill: reduce, full close, or flip across zero
        if new_q == 0:
            # Exact full close
            rpnl = cur_q * (px - cur_trade.entry) - fee
            prof = {
                **dict(cur_trade.profile or {}),
                "mark_price": str(px),
                "mark_time": ev.quote_time,
                "event_time": ev.event_time,
                "exit_quote_time": ev.quote_time,
                "exit_fee": str(fee),
                "exit_sleeve": ev.sleeve,
            }
            cur_trade.profile = prof
            cur_trade.closed = now
            cur_trade.exit = px
            cur_trade.reason = ev.reason
            cur_trade.profit = rpnl
            account.realized += rpnl
            by_sym.pop(sym, None)
        elif (cur_q > 0) == (new_q > 0):
            # Partial reduction
            closed_q = -dq  # Same sign as cur_q
            realized_slice = closed_q * (px - cur_trade.entry) - fee
            account.realized += realized_slice
            slice_prof = {
                **dict(cur_trade.profile or {}),
                "mark_price": str(px),
                "mark_time": ev.quote_time,
                "event_time": ev.event_time,
                "exit_quote_time": ev.quote_time,
                "exit_fee": str(fee),
                "exit_sleeve": ev.sleeve,
            }
            session.add(SimulationTrade(
                strategy=account.strategy,
                symbol=sym,
                opened=cur_trade.opened, performance=cur_trade.performance,
                closed=now,
                quantity=closed_q,
                entry=cur_trade.entry,
                exit=px,
                profit=realized_slice,
                reason=ev.reason,
                profile=slice_prof,
                stage=cur_trade.stage,
            ))
            cur_trade.quantity = new_q
            cur_trade.profile = {**dict(cur_trade.profile or {}), "mark_price": str(px), "mark_time": ev.quote_time}
        else:
            # Flip across zero in one fill: split fee proportionally between close leg and new open leg
            close_frac = abs(cur_q) / abs(dq)
            close_fee = fee * close_frac
            open_fee = fee - close_fee
            rpnl = cur_q * (px - cur_trade.entry) - close_fee
            cur_trade.profile = {
                **dict(cur_trade.profile or {}),
                "mark_price": str(px),
                "mark_time": ev.quote_time,
                "event_time": ev.event_time,
                "exit_quote_time": ev.quote_time,
                "exit_fee": str(close_fee),
                "exit_sleeve": ev.sleeve,
            }
            cur_trade.closed = now
            cur_trade.exit = px
            cur_trade.reason = ev.reason
            cur_trade.profit = rpnl
            account.realized += rpnl - open_fee

            net_side = 1 if new_q > 0 else -1
            new_prof = {
                "mark_price": str(px),
                "mark_time": ev.quote_time,
                "event_time": ev.event_time,
                "last_sleeve": ev.sleeve,
                "open_fee": str(open_fee),
            }
            new_trade = SimulationTrade(
                strategy=account.strategy,
                symbol=sym,
                opened=now, performance={"version": RESEARCH_ROUND, "reason": ev.reason},
                entry=px,
                quantity=new_q,
                profile=new_prof,
                stage=_net_stage(sleeves, sym, net_side),
            )
            session.add(new_trade)
            by_sym[sym] = new_trade

    # Refresh live mark prices, active protective stops, and stage on all surviving open net trades
    for sym, trade in by_sym.items():
        net_side = 1 if trade.quantity > 0 else -1
        prof = dict(trade.profile or {})
        q = valid_quotes.get(sym)
        if q is not None:
            prof["mark_price"] = str(D(q["price"]))
            prof["mark_time"] = int(q["timestamp"])
        prof["leverage"] = max((int(s["positions"][sym].get("leverage", 0)) for s in sleeves.values()
                                if sym in s["positions"]), default=0)
        stop_str = _net_protective_stop(sleeves, sym, net_side)
        if stop_str is not None:
            prof["stop_price"] = stop_str
        else:
            prof.pop("stop_price", None)
        prof.pop("deadband", None)
        trade.profile = prof
        trade.stage = _net_stage(sleeves, sym, net_side)
        if any(s["positions"].get(sym, {}).get("tp1_time") == now for s in sleeves.values()):
            trade.profile = {**trade.profile, "tp1_time": now}


def _hourly_is_fresh_for(snap: dict, end_s: int) -> bool:
    synced_at = snap.get("hourly_synced_at")
    if synced_at is not None and int(synced_at) < end_s:
        return False
    hourly = snap.get("hourly") or []
    if hourly:
        latest_ts = max(
            (int(b.get("timestamp", 0)) for b in hourly if int(b.get("timestamp", 0)) < end_s),
            default=0,
        )
        if latest_ts < end_s - HOUR:
            return False
    return True


def advance(
    session,
    account,
    snapshots: dict[str, dict],
    valid_quotes: dict[str, dict],
    open_trades: list[SimulationTrade],
    initial_equity: Decimal,
    now: int,
    tradable_fn,
) -> None:
    """Strictly causal sleeve advancement: pre-boundary bars/funding -> boundary open rebalance -> post-boundary bars/5s."""
    state = dict(account.signal_state) if isinstance(account.signal_state, dict) else {}
    sleeves = state.get("sleeves")
    if not isinstance(sleeves, dict) or "alpha" not in sleeves or "beta" not in sleeves:
        half_cap = initial_equity / D(2)
        sleeves = {
            "alpha": _init_sleeve_state(half_cap),
            "beta": _init_sleeve_state(half_cap),
        }
    else:
        sleeves = {
            k: {
                **v,
                "positions": {ps: _migrate_pos_state(pv, now) for ps, pv in (v.get("positions") or {}).items()},
                "cooldowns": dict(v.get("cooldowns") or {}),
                "pending_funding": list(v.get("pending_funding") or []),
            }
            for k, v in sleeves.items()
        }

    hour_now = (now // HOUR) * HOUR
    ext_maps: dict[str, dict[int, float]] = {}

    def _ensure_ext_maps(syms: set[str]) -> None:
        for sym in syms:
            if sym in ext_maps:
                continue
            hourly = (snapshots.get(sym) or {}).get("hourly") or []
            if hourly:
                ext_maps[sym] = _cached_ext_atr_map(sym, hourly, hour_now)

    _ensure_ext_maps({sym for k in ("alpha", "beta") for sym in sleeves[k]["positions"]})

    has_explicit_eligible = "eligible_symbols" in session.info
    raw_eligible = session.info.get("eligible_symbols", snapshots)
    eligible = {s for s in raw_eligible if s in RESEARCH_FILL_ORDER}
    native_in_snaps = [s for s in eligible if s in snapshots] if (raw_eligible != set() and eligible) else []

    boundary_px_by_end: dict[int, dict[str, Decimal]] = {}
    feats_by_end: dict[int, dict[str, dict]] = {}
    closed_1m_by_sym = {sym: _parse_closed_1m_bars(snap) for sym, snap in snapshots.items()}

    def _get_boundary_px(end_s: int) -> dict[str, Decimal]:
        if end_s not in boundary_px_by_end:
            bmap: dict[str, Decimal] = {}
            for sym, snap in snapshots.items():
                open_px = _boundary_traded_open(snap, closed_1m_by_sym[sym], end_s, now)
                if open_px is not None:
                    bmap[sym] = open_px
            boundary_px_by_end[end_s] = bmap
        return boundary_px_by_end[end_s]

    def _get_features(end_s: int) -> dict[str, dict]:
        if end_s not in feats_by_end:
            f_map: dict[str, dict] = {}
            for sym, snap in snapshots.items():
                if sym not in RESEARCH_FILL_ORDER:
                    continue
                if has_explicit_eligible and sym not in eligible and all(
                    sym not in sleeves[k]["positions"] for k in ("alpha", "beta")
                ):
                    continue
                if not _hourly_is_fresh_for(snap, end_s):
                    continue
                f = compute_asset_snapshot(
                    sym,
                    snap.get("hourly") or [],
                    snap.get("funding_history") or [],
                    end_s,
                    live_funding_rate=snap.get("funding_rate"),
                )
                if f is not None:
                    f_map[sym] = f
            feats_by_end[end_s] = f_map
        return feats_by_end[end_s]

    fill_events: list[tuple[int, int, int, FillEvent]] = []
    seq = 0

    def _emit(ev: FillEvent) -> None:
        nonlocal seq
        seq += 1
        # Order chronologically; at identical timestamp (e.g. boundary `end_s`), exits precede new entries.
        fill_events.append((ev.event_time, 1 if ev.reason == "ENTRY" else 0, seq, ev))

    account.status = "RUNNING"
    last_audit = dict(state.get("last_decision") or {})
    audit_updated = False
    any_boundary_attempted = False
    any_boundary_computed = False

    # Both sleeves observe the same boundary book. A later stop in one sleeve must
    # not change the other sleeve's leverage or drawdown at the earlier opening price.
    end_s = hour_now
    due = {spec.key for spec in SLEEVE_SPECS if native_in_snaps and now <= end_s + PORTFOLIO_WINDOW_MS
           and end_s % (spec.eval_hours * HOUR) == 0 and sleeves[spec.key].get("decision", 0) != end_s}
    active_native = [sym for sym in native_in_snaps if due and not _is_proven_closed_at_boundary(
        snapshots[sym], closed_1m_by_sym[sym], end_s, now)]
    bpx = _get_boundary_px(end_s) if due else {}
    all_fresh = bool(active_native) and all(_hourly_is_fresh_for(snapshots[s], end_s) for s in active_native)
    ready = all_fresh and (now >= end_s + MINUTE or all(s in bpx for s in active_native))
    for spec in SLEEVE_SPECS:
        s_state = sleeves[spec.key]
        s_state["_funding_events"] = []
        _settle_pending_funding_claims(s_state, snapshots, now, account)
        if ready:
            for ev in _advance_sleeve_stops_and_funding(
                s_state, spec, snapshots, valid_quotes, ext_maps, now, account,
                max_bar_ts=end_s - MINUTE, allow_live=False, funding_cutoff_min=end_s,
            ):
                _emit(ev)

    for spec in SLEEVE_SPECS:
        if spec.key not in due or not ready:
            continue
        s_state = sleeves[spec.key]
        any_boundary_attempted = True

        # Phase 2: Rebalance at exact boundary open `O[end_s]`.
        if has_explicit_eligible:
            for sym, pos in list(s_state["positions"].items()):
                if sym not in eligible and sym in bpx:
                    qty = D(pos["qty"])
                    close_side = -1 if qty > 0 else 1
                    exec_p = exec_price_with_slip(bpx[sym], close_side)
                    fee = abs(qty) * exec_p * fee_rate_for(sym)
                    pnl = qty * (exec_p - D(pos["entry"])) - fee
                    s_state["realized"] = str(D(s_state["realized"]) + pnl)
                    _record_pending_funding_claim(
                        s_state, sym, qty,
                        int(pos.get("last_funding_min", _floor_min(int(pos["opened"])))),
                        end_s, bpx[sym], end_s,
                    )
                    s_state["positions"].pop(sym, None)
                    _emit(FillEvent(
                        sleeve=spec.key, symbol=sym, dq=-qty, exec_price=exec_p, fee=fee,
                        reason="UNIVERSE_EXIT", event_time=end_s, quote_time=end_s,
                    ))

        f_map = _get_features(end_s)
        # A holding can trade again after a quiet hour. Its unavailable risk score
        # leaves it outside the selected portfolio, so it exits at the traded open.
        quiet_incumbents = {
            sym for sym in (s_state["positions"].keys() & bpx.keys()) - f_map.keys()
            if any(
                row.get("timestamp") == end_s - HOUR and row.get("turnover") == 0
                for row in reversed(snapshots[sym].get("hourly") or [])
            )
        }
        if f_map or quiet_incumbents:
            any_boundary_computed = True
            for sym, pos in s_state["positions"].items():
                if sym in f_map:
                    pos["ext_atr"] = round(float(f_map[sym]["ext_atr"]), 4)
                    pos["ext_atr_hour"] = end_s

            eq_quotes = {sym: {"price": str(bpx[sym]), "timestamp": end_s} for sym in bpx}
            for sym, q in valid_quotes.items():
                if int(q["timestamp"]) <= end_s:
                    eq_quotes.setdefault(sym, q)
            eq_s = _sleeve_equity(s_state, eq_quotes)
            pk_s = max(D(s_state.get("peak_equity", s_state["initial_cap"])), eq_s)
            s_state["peak_equity"] = str(pk_s)
            dd_s = float(max(D(0), 1 - eq_s / pk_s)) if pk_s > 0 else 0.0

            frozen_syms: set[str] = set()
            frozen_clusters: dict[int, int] = {}
            frozen_notional = D(0)
            incumbents: dict[str, int] = {}
            for sym, pos in s_state["positions"].items():
                if sym not in bpx or (sym not in f_map and sym not in quiet_incumbents):
                    frozen_syms.add(sym)
                    cid = SYMBOL_CLUSTER.get(sym, 9)
                    frozen_clusters[cid] = frozen_clusters.get(cid, 0) + 1
                    frozen_notional += abs(D(pos["qty"])) * D(pos["mark_px"])
                else:
                    incumbents[sym] = 1 if D(pos["qty"]) > 0 else -1

            frozen_gw = float(frozen_notional / eq_s) if eq_s > 0 else 0.0
            cooldown_syms = {sym for sym, unlock in s_state["cooldowns"].items() if int(unlock) > end_s}
            blocked_new = frozen_syms | cooldown_syms | {
                sym for sym in f_map
                if (has_explicit_eligible and sym not in eligible) or sym not in bpx
            }

            portfolio_equity = sum((_sleeve_equity(s, eq_quotes) for s in sleeves.values()), D(0))
            portfolio_peak = max(D(state.get("portfolio_peak", initial_equity)), portfolio_equity)
            state["portfolio_peak"] = str(portfolio_peak)
            held_distances = {(sym, side): float(side * (bpx[sym] - D(s_state["positions"][sym]["stop_px"])) / bpx[sym])
                              for sym, side in incumbents.items()}
            targets, audit = select_sleeve_targets(
                f_map,
                spec,
                incumbents,
                blocked_new=blocked_new,
                drawdown=dd_s, held_distances=held_distances,
                portfolio_drawdown=float(1 - portfolio_equity / portfolio_peak),
                frozen_clusters=frozen_clusters,
                frozen_gross_weight=frozen_gw,
                max_picks=max(0, spec.top_k - len(frozen_syms)),
            )

            # Exit incumbents that lost signal or flipped sign
            for sym in sorted(incumbents):
                tgt_w = targets.get(sym, 0.0)
                cur_side = incumbents[sym]
                if tgt_w == 0.0 or (cur_side > 0) != (tgt_w > 0):
                    pos = s_state["positions"].pop(sym)
                    qty = D(pos["qty"])
                    close_side = -cur_side
                    exec_p = exec_price_with_slip(bpx[sym], close_side)
                    fee = abs(qty) * exec_p * fee_rate_for(sym)
                    pnl = qty * (exec_p - D(pos["entry"])) - fee
                    s_state["realized"] = str(D(s_state["realized"]) + pnl)
                    _record_pending_funding_claim(
                        s_state, sym, qty,
                        int(pos.get("last_funding_min", _floor_min(int(pos["opened"])))),
                        end_s, bpx[sym], end_s,
                    )
                    rsn = "OPPOSITE_SIGNAL" if (tgt_w != 0.0 and sym not in cooldown_syms) else "TREND_EXIT"
                    _emit(FillEvent(
                        sleeve=spec.key, symbol=sym, dq=-qty, exec_price=exec_p, fee=fee,
                        reason=rsn, event_time=end_s, quote_time=end_s,
                    ))

            peer_positions = sleeves["beta" if spec.key == "alpha" else "alpha"]["positions"]
            for sym in targets.keys() & peer_positions.keys():
                peer = peer_positions[sym]
                peer_units = _flex_units(peer)
                if peer_units:
                    side = 1 if peer_units > 0 else -1
                    ceiling = holding_ceiling(side, bpx[sym], D(peer.get("flex_basis", peer["entry"])),
                                              D(peer["stop_px"]), SLIP_RATE)
                    audit[sym]["leverage"] = min(audit[sym]["leverage"], ceiling)
            frozen_flex = sum(abs(_flex_units(s_state["positions"][sym])) * D(s_state["positions"][sym]["mark_px"])
                              for sym in frozen_syms)
            available_gross = max(0., FLEX_GROSS_CAP[DUAL_ALPHA_BETA] - float(frozen_flex / eq_s)) if eq_s > 0 else 0.
            for sym in targets:
                for sleeve in sleeves.values():
                    leg = sleeve["positions"].get(sym)
                    if leg and protected(leg):
                        audit[sym]["leverage"] = min(audit[sym]["leverage"], int(leg.get("leverage", 0)))
            desired_gross = sum(abs(w) * audit[sym]["leverage"] for sym, w in targets.items())
            gross_scale = min(1., available_gross / desired_gross) if desired_gross else 1.
            for sym in incumbents:
                if sym in targets and sym in s_state["positions"]:
                    margin_units = D(str(targets[sym] * gross_scale)) * eq_s / bpx[sym]
                    _adjust_sleeve(sleeves, spec.key, sym, bpx[sym], audit[sym]["leverage"], margin_units, eq_quotes)

            # Open new positions (`open_close_only=True`) in research symbol order within post-fee <= 1.00x sleeve cap
            for sym in RESEARCH_FILL_ORDER:
                if sym not in targets:
                    continue
                w = targets[sym]
                if len(s_state["positions"]) >= spec.top_k:
                    break
                if sym in s_state["positions"] or sym in blocked_new or sym not in bpx:
                    continue
                if not tradable_fn(session, sym):
                    continue
                eq_cur = _sleeve_equity(s_state, eq_quotes)
                if eq_cur <= 0:
                    break
                used_g = sum(
                    (
                        abs(D(p["qty"])) * (bpx[s] if s in bpx else D(p["mark_px"]))
                        for s, p in s_state["positions"].items()
                    ),
                    D(0),
                )
                f_rate = fee_rate_for(sym)
                max_g = D(str(spec.max_gross_lev))
                rem_not = max(D(0), max_g * eq_cur - used_g) / (D(1) + max_g * (f_rate + SLIP_RATE))
                req_not = min(D(str(f"{abs(w):.8f}")), D(str(spec.max_slot_lev))) * eq_cur
                notional = min(req_not, rem_not)
                if notional < D(s_state["initial_cap"]) * MIN_FILL_FRACTION_OF_INITIAL_CAPITAL:
                    continue

                raw_px = bpx[sym]
                side = 1 if w > 0 else -1
                qty = (notional / raw_px) * D(side)
                exec_p = exec_price_with_slip(raw_px, side)
                fee = abs(qty) * exec_p * f_rate
                s_state["realized"] = str(D(s_state["realized"]) - fee)

                f = f_map[sym]
                r_unit = f["r_down"] if (spec.use_semi_vol and side > 0) else (
                    f["r_up"] if (spec.use_semi_vol and side < 0) else f["r_yz"]
                )
                r_px = max(exec_p * D(str(max(0.008, r_unit))), D("1e-9"))
                stop_px = exec_p - D(side) * D(str(spec.sl_r)) * r_px
                # Start `peak_bar = end_s - MINUTE` and `live_quote_time = end_s - 1` so the opening minute
                # itself is fully monitored; `last_funding_min = end_s` excludes same-minute pre-open settlement.
                s_state["positions"][sym] = {
                    "qty": str(qty),
                    "leverage": 0,
                    "entry": str(exec_p),
                    "opened": end_s,
                    "r_px": str(r_px),
                    "peak_px": str(exec_p),
                    "bar_peak_px": str(exec_p),
                    "live_peak_px": str(exec_p),
                    "peak_bar": end_s - MINUTE,
                    "stop_px": str(stop_px),
                    "bar_stop_px": str(stop_px),
                    "live_stop_px": str(stop_px),
                    "stage": 0,
                    "bar_stage": 0,
                    "live_stage": 0,
                    "live_quote_time": end_s - 1,
                    "last_funding_min": end_s,
                    "last_funding_ts": end_s,
                    "ext_atr": round(float(f["ext_atr"]), 4),
                    "ext_atr_hour": end_s,
                    "mark_px": str(exec_p),
                }
                _adjust_sleeve(sleeves, spec.key, sym, raw_px, audit[sym]["leverage"], qty * D(str(gross_scale)), eq_quotes)
                _emit(FillEvent(
                    sleeve=spec.key, symbol=sym, dq=qty, exec_price=exec_p, fee=fee,
                    reason="ENTRY", event_time=end_s, quote_time=end_s,
                ))

            s_state["decision"] = end_s
            last_audit[spec.key] = {
                "end": end_s,
                "equity": str(round(_sleeve_equity(s_state, eq_quotes), 4)),
                "targets": {sym: round(w, 5) for sym, w in targets.items()},
                "top": sorted(audit.items(), key=lambda kv: -abs(kv[1]["entry"]))[:5],
            }
            audit_updated = True
            account.decision = max(int(account.decision or 0), end_s)

    # Apply opening-minute and later protection after both boundary decisions, including
    # on ticks when data is still arriving. A stop during a wait prevents a later rewind.
    for spec in SLEEVE_SPECS:
        s_state = sleeves[spec.key]
        if spec.key not in due or not ready:
            s_state["peak_equity"] = str(max(D(s_state.get("peak_equity", s_state["initial_cap"])),
                                             _sleeve_equity(s_state, valid_quotes)))
        _ensure_ext_maps(set(s_state["positions"]))
        events = _advance_sleeve_stops_and_funding(s_state, spec, snapshots, valid_quotes, ext_maps, now, account)
        for ev in events:
            _emit(ev)
        if events and spec.key in due and not ready:
            s_state["decision"] = end_s
            last_audit[spec.key] = {"end": end_s, "skipped": "POST_BOUNDARY_PROTECTIVE_FILL",
                                    "wait_reason": "STALE_HOURLY" if not all_fresh else "BOUNDARY_BAR_UNREADY"}
            audit_updated = True

    if any_boundary_computed or audit_updated:
        state["last_decision"] = last_audit
    elif (any_boundary_attempted or all(int(sleeves[k].get("decision", 0)) == 0 for k in ("alpha", "beta"))) and (
        not open_trades and not any(sleeves[k]["positions"] for k in ("alpha", "beta"))
    ):
        account.status = "WAITING_BARS"

    fill_events.sort(key=lambda item: (item[0], item[1], item[2]))
    _apply_fill_events_to_net_trades(
        session, account, open_trades, [item[3] for item in fill_events], sleeves, valid_quotes, now,
    )
    state["portfolio_peak"] = str(max(D(state.get("portfolio_peak", initial_equity)),
                                      sum((_sleeve_equity(s, valid_quotes) for s in sleeves.values()), D(0))))
    from finance_analysis.database.models.crypto_simulation import SimulationFunding
    for sleeve in sleeves.values():
        for symbol, timestamp, quantity, cost in sleeve.pop("_funding_events", []):
            session.add(SimulationFunding(strategy=account.strategy, symbol=symbol, timestamp=timestamp,
                                          quantity=quantity, cost=cost))
    state["sleeves"] = sleeves
    account.signal_state = state
