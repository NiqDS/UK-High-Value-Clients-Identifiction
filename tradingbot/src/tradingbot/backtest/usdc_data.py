"""Strict offline ingestion of quote-labelled USDC research candles.

A manifest records *declared* provenance, not independent verification that a
vendor supplied genuine prices. No network, automatic conversion, or USDT
fallback is permitted.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import UTC, datetime
from pathlib import Path

from ..exchange.models import Candle
from ..strategy.daily_policy import DAY_MS, finite

HOUR_MS = 3_600_000
HEADER = ["timestamp", "open", "high", "low", "close", "volume"]


def _day_ms(value: str) -> int:
    day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)
    if day.strftime("%Y-%m-%d") != value:
        raise ValueError("Use canonical UTC dates")
    return int(day.timestamp() * 1000)


def load_usdc_candles(
    root: Path, *, symbol: str, timeframe: str, start: str, end_exclusive: str
) -> list[Candle]:
    """Load one complete UTC range (end exclusive) declared in manifest.json.

    Filenames are derived from the exact pair and timeframe. Input bytes are
    checked against the declared hash before parsing; missing data fail closed.
    """
    base, sep, quote = symbol.partition("/")
    if not sep or quote != "USDC" or not base.isascii() or not base.isalnum():
        raise ValueError("An exact USDC spot symbol is required")
    if timeframe not in ("1d", "1h"):
        raise ValueError("Only daily and hourly candles are supported")
    step = DAY_MS if timeframe == "1d" else HOUR_MS
    first, end = _day_ms(start), _day_ms(end_exclusive)
    if first >= end:
        raise ValueError("Empty or reversed research period")

    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("quote") != "USDC":
        raise ValueError("Manifest quote must be USDC")
    filename = f"{base}USDC_{timeframe}.csv"
    entry = manifest["files"].get(filename)
    if not isinstance(entry, dict) or (entry.get("symbol"), entry.get("timeframe")) != (
        symbol,
        timeframe,
    ):
        raise ValueError("Missing or mismatched symbol/timeframe provenance")
    if not isinstance(entry.get("source"), str) or not entry["source"].strip():
        raise ValueError("A declared data source is required")
    if entry.get("start") != start or entry.get("end_exclusive") != end_exclusive:
        raise ValueError("Manifest range does not match requested UTC range")

    raw = (root / filename).read_bytes()
    if hashlib.sha256(raw).hexdigest() != entry.get("sha256"):
        raise ValueError("CSV SHA-256 mismatch")
    reader = csv.reader(io.StringIO(raw.decode("utf-8")))
    if next(reader, None) != HEADER:
        raise ValueError("Invalid OHLCV CSV header")
    result = []
    for row in reader:
        if len(row) != len(HEADER):
            raise ValueError("Malformed OHLCV row")
        timestamp = int(row[0])
        if str(timestamp) != row[0] or timestamp != first + len(result) * step:
            raise ValueError("Missing, duplicate, unordered or off-grid candle")
        if timestamp >= end:
            raise ValueError("Unexpected candle beyond requested range")
        o, h, low, c, v = map(float, row[1:])
        for price in (o, h, low, c):
            finite(price, positive=True)
        finite(v)
        if not low <= min(o, c) <= max(o, c) <= h:
            raise ValueError("Invalid OHLC range")
        result.append(Candle(timestamp, o, h, low, c, v))
    if len(result) != (end - first) // step:
        raise ValueError("Incomplete UTC candle range")
    return result
