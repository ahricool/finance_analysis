"""Native, point-in-time minute inputs for alert context and missed protection checks."""

from base64 import b64decode, b64encode
from datetime import UTC, datetime
from math import isfinite, log, sqrt
from struct import Struct
import zlib

from .analysis_window import MINUTE, observed

MINUTES = 24 * 60
# UTC closing minute number, low, high, close. A missing minute never becomes a flat candle.
Minute = tuple[int, float, float, float]
_RECORD = Struct("!Iddd")
_MAX_BYTES = MINUTES * _RECORD.size


def stock_minutes(symbol, bars, now, previous=(), session_start=None) -> list[Minute]:
    """Keep prior CN/HK session data for alerts without merging competing same-day snapshots."""
    end = int(now.timestamp()) // 60
    first = end - MINUTES + 1
    prior = {row[0]: row for row in previous if first <= row[0] <= session_start} if session_start is not None else {}
    by_close = {}
    for bar in bars:
        if bar.symbol != symbol or not bar.confirmed or bar.received_at > now:
            continue
        close = int(bar.bar_time.timestamp()) // 60 + 1
        if first <= close <= end and (close not in by_close or bar.received_at >= by_close[close].received_at):
            by_close[close] = bar
    for close, bar in by_close.items():
        if not bar.partial and not bar.sampled and observed(bar) and bar.is_valid():
            prior[close] = (close, float(bar.low), float(bar.high), float(bar.close))
        else:
            prior.pop(close, None)
    return [prior[close] for close in sorted(prior)]


def contract_minutes(rows, now_ms) -> list[Minute]:
    """Project received Binance closes without constructing 1440 Decimal candles."""
    end = now_ms // 60_000
    by_close = {}
    for row in rows:
        if row.get("closed") is not True or row["timestamp"] % 60_000:
            continue
        close = row["timestamp"] // 60_000 + 1
        if not end - MINUTES < close <= end:
            continue
        received = row.get("received_at_ms", row.get("event_time", 0))
        if received <= now_ms and (close not in by_close or received >= by_close[close][0]):
            by_close[close] = (received, row)
    result = []
    for close in sorted(by_close):
        row = by_close[close][1]
        op, lo, hi, price = float(row["open"]), float(row["low"]), float(row["high"]), float(row["close"])
        is_flat_zero = row["volume"] == 0 and op == lo == hi == price
        if (0 < lo <= price <= hi and lo <= op <= hi and isfinite(hi)
                and row["volume"] >= 0 and not is_flat_zero and not row.get("sampled") and not row.get("partial")):
            result.append((close, lo, hi, price))
    return result


def context_24h(minutes: list[Minute]):
    """Realized volatility is the Euclidean norm of adjacent log returns, expressed in percent."""
    low = min(row[1] for row in minutes)
    high = max(row[2] for row in minutes)
    variance = 0.0
    pairs = 0
    for prev, current in zip(minutes, minutes[1:]):
        if current[0] == prev[0] + 1:
            variance += log(current[3] / prev[3]) ** 2
            pairs += 1
    return {
        "bars": len(minutes),
        "adjacent_pairs": pairs,
        "range_position_pct": 100 * (minutes[-1][3] - low) / (high - low) if high > low else None,
        "realized_volatility_pct": 100 * sqrt(variance) if pairs else None,
    }


def pack_history(minutes: list[Minute]):
    """Compact older OHLC extremes for the short-lived Redis queue; keep latest close explicit."""
    raw = b"".join(_RECORD.pack(*row) for row in minutes[:-1])
    return b64encode(zlib.compress(raw, level=1)).decode("ascii") if raw else None


def replay_candles(sample, since):
    """Unpack only when a position needs earlier candles. Legacy observations carry all candles uncompressed."""
    encoded = sample.get("history_24h")
    if encoded and (not since or datetime.fromisoformat(since) + MINUTE < datetime.fromisoformat(sample["at"])):
        if len(encoded) > _MAX_BYTES * 2:
            raise ValueError("Oversized alert history")
        reader = zlib.decompressobj()
        raw = reader.decompress(b64decode(encoded, validate=True), _MAX_BYTES)
        if not reader.eof or reader.unused_data or len(raw) % _RECORD.size:
            raise ValueError("Invalid alert history")
        first = int(datetime.fromisoformat(since).timestamp()) // 60 if since else -1
        for close, low, high, price in _RECORD.iter_unpack(raw):
            if close <= first:
                continue
            at = datetime.fromtimestamp(close * 60, UTC).isoformat()
            if not since or at > since:
                yield at, low, high, price
    yield from sample["candles"]


def recovery_history(minutes: list[Minute]):
    """Replay consumed pullbacks across the trailing day, never across a missing minute.

    Only recovery has a predecessor that can be older than the table's local window.
    Skip impossible historical touches with a conservative path-efficiency bound.
    Every candidate and the entire active lifetime are evaluated by the shared rules.
    """
    from decimal import Decimal
    from types import SimpleNamespace

    import numpy as np

    from .opportunities import CONFIG, recoveries
    from .rules import RULES

    size = CONFIG.background
    lifetime = RULES["trend_recovery"].lifetime
    first = len(minutes) - 1
    while first > 0 and minutes[first][0] == minutes[first - 1][0] + 1:
        first -= 1
    minutes = minutes[first:]
    if len(minutes) <= CONFIG.minimum_background:
        return []
    _, low, high, price = np.asarray(minutes).T
    close = np.log(price)
    # For minute i qualification uses closes i-size through i-1. Early windows may be shorter.
    path = np.r_[0., np.cumsum(np.abs(np.diff(close)))]
    end = np.arange(CONFIG.minimum_background, len(minutes))
    start = np.maximum(0, end - size)
    possible = np.abs(close[end - 1] - close[start]) + 1e-10 >= (
        CONFIG.trend_efficiency * (path[end - 1] - path[start])
    )
    # Both prior distance >= 0.5 ATR and touch within 0.3 ATR must be possible.
    # Use just the necessary bound, retaining borderline values for the exact replay.
    delta = close[end - 1] - close[start]
    ema = price[start].copy()
    for step in range(1, size):
        ema += 2 / 21 * (price[np.maximum(start, end - size + step)] - ema)
    side = np.sign(delta)
    extreme = np.where(side > 0, low[end], high[end])
    distance = side * (price[end - 1] - ema)
    tolerance = 1e-10 * price[end - 1]
    possible &= (delta != 0) & (distance >= -tolerance)
    possible &= (extreme - ema) * side <= 2 * CONFIG.touch_atr * distance + tolerance
    eligible = end[possible]
    visible = max(0, len(minutes) - lifetime)
    if not len(eligible) or eligible[-1] < visible:
        return []
    indices = [*eligible[eligible < visible], *range(visible, len(minutes))]
    # Only the short background of each possible earlier touch needs Decimal OHLC.
    bars = [None] * len(minutes)
    for i in [0, *indices]:
        for j in range(i, max(-1, i - size - 1), -1):
            if bars[j] is not None:
                break
            stamp, low, high, price = minutes[j]
            at = datetime.fromtimestamp(stamp * 60, UTC)
            bars[j] = SimpleNamespace(bar_time=at - MINUTE, received_at=at, source="native",
                                      low=Decimal(str(low)), high=Decimal(str(high)), close=Decimal(str(price)))
    return recoveries(bars, bars[visible].bar_time, bars[0].bar_time, indices=indices)
