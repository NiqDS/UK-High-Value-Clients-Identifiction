"""Synthetic USDC inputs only; no historical returns or venue certification."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from tradingbot.backtest.usdc_data import load_usdc_candles
from tradingbot.config import Config
from tradingbot.domain import Side
from tradingbot.strategy.base import MarketData
from tradingbot.strategy.daily_policy import DAY_MS, signal_identity, validate_daily_window
from tradingbot.strategy.trend import DonchianBreakoutStrategy

START = "2026-01-01"
END = "2026-02-21"
FIRST = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000)
PROFILE = Path(__file__).resolve().parents[1] / "config.bybiteu-daily-paper.yaml"
SYMBOLS = yaml.safe_load(PROFILE.read_text())["exchange"]["symbols_allowlist"]


def fixture(root, symbol="BTC/USDC", timeframe="1d", edit=lambda rows: rows, **metadata):
    filename = symbol.replace("/", "") + "_" + timeframe + ".csv"
    step = DAY_MS if timeframe == "1d" else 3_600_000
    count = 51 * DAY_MS // step
    rows = [[FIRST + i * step, 100, 102, 90, 101, 1] for i in range(count)]
    rows[-1][2:5] = [105, 90, 104]
    raw = (
        "timestamp,open,high,low,close,volume\n"
        + "\n".join(",".join(map(str, row)) for row in edit(rows))
        + "\n"
    ).encode()
    (root / filename).write_bytes(raw)
    entry = {
        "symbol": symbol,
        "timeframe": timeframe,
        "start": START,
        "end_exclusive": END,
        "source": "synthetic-test-only",
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    entry.update(metadata)
    (root / "manifest.json").write_text(json.dumps({"quote": "USDC", "files": {filename: entry}}))


def load(root, symbol="BTC/USDC", timeframe="1d"):
    return load_usdc_candles(
        root, symbol=symbol, timeframe=timeframe, start=START, end_exclusive=END
    )


@pytest.mark.parametrize("symbol", SYMBOLS)
def test_usdc_daily_fixture_matches_strategy_and_identity(tmp_path, symbol):
    fixture(tmp_path, symbol)
    bars = load(tmp_path, symbol)
    validate_daily_window(bars, FIRST + 51 * DAY_MS, 51)
    cfg = Config(**yaml.safe_load(PROFILE.read_text()))
    assert cfg.app.dry_run
    strategy = DonchianBreakoutStrategy(cfg.strategy)
    [signal] = strategy.generate_signals(MarketData(symbol, candles=bars))
    assert signal.side is Side.BUY and signal.stop_price == 90
    assert signal.price == 104
    assert signal.client_order_id == signal_identity(symbol, bars[-1].timestamp, 50, 15)
    assert signal.client_order_id != signal_identity(
        symbol.replace("USDC", "USDT"), bars[-1].timestamp, 50, 15
    )


def test_complete_hourly_input(tmp_path):
    fixture(tmp_path, timeframe="1h")
    assert len(load(tmp_path, timeframe="1h")) == 51 * 24


@pytest.mark.parametrize(
    "edit",
    [
        lambda rows: rows[:-1],
        lambda rows: rows[:5] + rows[6:],
        lambda rows: rows[:5] + [rows[4]] + rows[5:],
        lambda rows: rows[::-1],
        lambda rows: rows[:-1] + [[*rows[-1][:2], "NaN", *rows[-1][3:]]],
        lambda rows: rows[:-1] + [[*rows[-1][:-1], -1]],
        lambda rows: rows[:-1] + [[*rows[-1][:2], 99, *rows[-1][3:]]],
        lambda rows: rows + [[FIRST + 51 * DAY_MS, 100, 102, 90, 101, 1]],
        lambda rows: [[str(rows[0][0]) + ".5", *rows[0][1:]]] + rows[1:],
    ],
)
def test_bad_grid_or_ohlcv_is_rejected(tmp_path, edit):
    fixture(tmp_path, edit=edit)
    with pytest.raises(ValueError):
        load(tmp_path)


@pytest.mark.parametrize(
    "metadata",
    [
        {"symbol": "BTC/USDT"},
        {"timeframe": "1h"},
        {"source": ""},
        {"end_exclusive": "2026-03-01"},
        {"sha256": "0" * 64},
    ],
)
def test_bad_provenance_is_rejected(tmp_path, metadata):
    # Set manifest metadata after fixture construction, independent of file naming.
    fixture(tmp_path)
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["files"]["BTCUSDC_1d.csv"].update(metadata)
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        load(tmp_path)


def test_no_usdt_fallback_or_unlabelled_data(tmp_path):
    fixture(tmp_path, symbol="BTC/USDT")
    with pytest.raises(ValueError):
        load(tmp_path)
    with pytest.raises(ValueError):
        load(tmp_path, "BTC/USDT")


def test_tampered_bytes_fail_before_parsing(tmp_path):
    fixture(tmp_path)
    with (tmp_path / "BTCUSDC_1d.csv").open("ab") as file:
        file.write(b"\n")
    with pytest.raises(ValueError, match="SHA-256"):
        load(tmp_path)
