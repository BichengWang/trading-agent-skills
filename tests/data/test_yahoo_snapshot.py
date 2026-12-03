"""Tests for the deterministic market-data verification snapshot (#830/#881)."""

from __future__ import annotations

import json
from math import sqrt

import pandas as pd
import pytest

import ta_skills.data.vendors.yahoo.snapshot as validator
from ta_skills.data.errors import NoMarketDataError
from ta_skills.tools import call_tool


def _sample_ohlcv() -> pd.DataFrame:
    dates = pd.bdate_range("2026-04-01", "2026-05-20")
    closes = [100 + i for i in range(len(dates))]
    return pd.DataFrame(
        {
            "Date": dates,
            "Open": [c - 0.5 for c in closes],
            "High": [c + 1.0 for c in closes],
            "Low": [c - 1.0 for c in closes],
            "Close": closes,
            "Volume": [1_000_000 + i for i in range(len(dates))],
        }
    )


@pytest.mark.unit
class TestVerifiedSnapshot:
    def test_excludes_future_rows(self, monkeypatch):
        data = pd.concat(
            [
                _sample_ohlcv(),
                pd.DataFrame(
                    {
                        "Date": [pd.Timestamp("2026-06-01")],
                        "Open": [999.0],
                        "High": [999.0],
                        "Low": [999.0],
                        "Close": [999.0],
                        "Volume": [999],
                    }
                ),
            ],
            ignore_index=True,
        )
        monkeypatch.setattr(validator, "load_ohlcv", lambda s, d, fill_gaps=True: data)

        snap = validator.build_verified_market_snapshot("COF", "2026-05-13")
        assert "Verified market data snapshot for COF" in snap
        assert "Requested analysis date: 2026-05-13" in snap
        assert "Latest trading row used: 2026-05-13" in snap
        assert "999.00" not in snap  # future row excluded
        assert "boll_lb" in snap  # indicators present

    def test_uses_previous_trading_day_when_date_is_weekend(self, monkeypatch):
        monkeypatch.setattr(validator, "load_ohlcv", lambda s, d, fill_gaps=True: _sample_ohlcv())
        # 2026-05-16 is a Saturday; latest row should be Fri 2026-05-15
        snap = validator.build_verified_market_snapshot("COF", "2026-05-16")
        assert "Latest trading row used: 2026-05-15" in snap
        assert "Recent verified closes" in snap

    def test_raises_when_no_rows_on_or_before_date(self, monkeypatch):
        monkeypatch.setattr(validator, "load_ohlcv", lambda s, d, fill_gaps=True: _sample_ohlcv())
        with pytest.raises(NoMarketDataError):
            validator.build_verified_market_snapshot("COF", "2020-01-01")

    def test_raises_on_empty_data(self, monkeypatch):
        monkeypatch.setattr(validator, "load_ohlcv", lambda s, d, fill_gaps=True: pd.DataFrame())
        with pytest.raises(NoMarketDataError):
            validator.build_verified_market_snapshot("COF", "2026-05-13")

    def test_look_back_window_capped_at_30(self, monkeypatch):
        monkeypatch.setattr(validator, "load_ohlcv", lambda s, d, fill_gaps=True: _sample_ohlcv())
        snap = validator.build_verified_market_snapshot("COF", "2026-05-20", look_back_days=999)
        # last-N closes table has at most 30 data rows
        close_rows = [ln for ln in snap.splitlines() if ln.startswith("| 2026-")]
        assert 0 < len(close_rows) <= 30


@pytest.mark.unit
class TestTool:
    def test_tool_delegates_to_builder(self, monkeypatch):
        monkeypatch.setattr(validator, "load_ohlcv", lambda s, d, fill_gaps=True: _sample_ohlcv())
        out = call_tool("get_verified_market_snapshot", "COF", "2026-05-20", curr_date="2026-05-20")
        assert "Verified market data snapshot for COF" in out

    def test_tool_reports_unavailable_data_without_aborting(self, monkeypatch):
        def missing(*args, **kwargs):
            raise NoMarketDataError("COF", "COF", "no price rows")

        monkeypatch.setattr(validator, "load_ohlcv", missing)
        out = call_tool("get_verified_market_snapshot", "COF", "2026-05-20", curr_date="2026-05-20")
        assert out.startswith("NO_DATA_AVAILABLE:")
        assert "no price rows" in out
        assert "Do not claim exact prices" in out


@pytest.mark.unit
class TestSnapshotIndicatorSet:
    def test_the_registry_is_the_single_source_of_the_snapshot_set(self):
        from ta_skills.data.indicator_registry import INDICATORS

        expected = tuple(name for name, spec in INDICATORS.items() if spec.in_snapshot)
        assert expected == validator.DEFAULT_SNAPSHOT_INDICATORS
        assert len(expected) == 14 and "mfi" in expected and "kdjk" in expected

    def test_every_registry_snapshot_name_appears_in_the_table(self, monkeypatch):
        monkeypatch.setattr(validator, "load_ohlcv", lambda s, d, fill_gaps=True: _sample_ohlcv())
        snap = validator.build_verified_market_snapshot("COF", "2026-05-20")
        for name in validator.DEFAULT_SNAPSHOT_INDICATORS:
            assert f"| {name} |" in snap


def test_json_packet_from_one_batch_matches_hand_calculated_numbers(monkeypatch):
    days = pd.bdate_range("2025-01-01", periods=206)
    close = pd.Series(range(1, 207), dtype=float)
    frame = pd.DataFrame(
        {
            "Date": days,
            "Open": close,
            "High": close + 1,
            "Low": close - 1,
            "Close": close,
            "Volume": 1000,
        }
    )
    cutoff = days[-2].date().isoformat()
    # A later bar carries a large close. Neither indicators nor recent closes may see it.
    frame.loc[205, "Close"] = 9999
    calls = []

    def fetch(symbol, date, *, fill_gaps):
        calls.append((symbol, date, fill_gaps))
        return frame.iloc[::-1]

    monkeypatch.setattr(validator, "load_ohlcv", fetch)
    output = call_tool(
        "get_verified_market_snapshot", "ABC", cutoff, curr_date="2099-01-01", output_format="json"
    )
    packet = json.loads(output)
    assert calls == [("ABC", cutoff, False)]
    assert packet["as_of"] == packet["session_date"] == cutoff
    assert packet["ohlcv"]["Close"] == 205
    assert packet["recent_closes"][-1] == {"date": cutoff, "close": 205}
    readings = packet["indicators"]
    for indicator, expected in {
        "close_50_sma": 180.5,
        "close_200_sma": 105.5,
        "boll": 195.5,
        "boll_ub": 195.5 + 2 * sqrt(35),
        "boll_lb": 195.5 - 2 * sqrt(35),
        "atr": 2,
        "rsi": 100,
        "mfi": 100,
    }.items():
        assert readings[indicator]["value"] == pytest.approx(expected)
        assert readings[indicator]["missing_reason"] is None

    def weighted_ema(span):
        weights = [(1 - 2 / (span + 1)) ** lag for lag in range(205)]
        return sum(w * (205 - lag) for lag, w in enumerate(weights)) / sum(weights)

    assert readings["macd"]["value"] == pytest.approx(weighted_ema(12) - weighted_ema(26))
    assert readings["macd"]["parameters"] == {"fast": 12, "slow": 26, "signal": 9}
    assert readings["rsi"]["unit"] == "index points"
    assert readings["atr"]["unit"] == packet["price_unit"]
    assert packet["source"] and "auto_adjust=True" in packet["adjustment"]
    assert "| close_50_sma | 180.50 |" in validator.render_technical_packet(packet)
    assert len(calls) == 1


def test_short_history_and_missing_fields_do_not_produce_numeric_signals(monkeypatch):
    data = _sample_ohlcv()
    data.loc[data.index[-1], "High"] = float("inf")
    monkeypatch.setattr(validator, "load_ohlcv", lambda *args, **kwargs: data)
    packet = validator.build_technical_packet("AAPL", "2026-05-24")
    assert packet["session_date"] == "2026-05-20"
    assert packet["ohlcv"]["High"] is None
    assert packet["indicators"]["mfi"]["value"] is None
    assert "High" in packet["indicators"]["mfi"]["missing_reason"]
    assert packet["indicators"]["close_200_sma"]["value"] is None
    assert "200" in packet["indicators"]["close_200_sma"]["missing_reason"]
    assert packet["indicators"]["rsi"]["value"] == 100
    json.dumps(packet, allow_nan=False)


def test_all_registered_daily_indicators_include_custom_computations(monkeypatch):
    from ta_skills.data.indicator_registry import INDICATORS
    from ta_skills.data.indicators import supertrend_by_timeframe

    days = pd.bdate_range("2025-01-01", periods=255)
    close = pd.Series([100 + ((i * 7) % 13) + i / 10 for i in range(len(days))])
    frame = pd.DataFrame(
        {
            "Date": days,
            "Open": close,
            "High": close + 1,
            "Low": close - 1,
            "Close": close,
            "Volume": 100,
        }
    )
    monkeypatch.setattr(validator, "load_ohlcv", lambda *args, **kwargs: frame)
    cutoff = days[-1].date().isoformat()
    out = call_tool(
        "get_verified_market_snapshot",
        "ABC",
        cutoff,
        curr_date=cutoff,
        output_format="json",
        indicators="all",
    )
    readings = json.loads(out)["indicators"]
    assert set(readings) == set(INDICATORS)
    assert all(i["value"] is not None and not i["missing_reason"] for i in readings.values())
    d = close.diff()
    expected_obv = (sum(d > 0) - sum(d < 0)) * 100
    assert readings["obv"]["value"] == expected_obv
    assert readings["obv"]["unit"] == "vendor-reported volume units"
    assert readings["obv"]["parameters"]["base_date"] == days[0].date().isoformat()
    assert readings["z_score"]["value"] == pytest.approx(
        (close.iloc[-1] - close.tail(20).mean()) / close.tail(20).std()
    )
    assert readings["z_score"]["unit"] == "standard deviations"
    assert readings["supertrend"]["value"] == pytest.approx(
        supertrend_by_timeframe(frame)["daily"]["level"]
    )
    signs = (close.diff(4).dropna() < 0).tolist()[::-1]
    streak = next((i for i, side in enumerate(signs) if side != signs[0]), len(signs))
    assert readings["td_9"]["value"] == min(streak, 9) * (1 if signs[0] else -1)
    assert readings["td_9"]["unit"] == "signed setup count"


def test_undefined_custom_or_volumeless_indicator_is_missing(monkeypatch):
    frame = _sample_ohlcv()
    frame["Close"] = 100.0
    frame["Volume"] = 0
    monkeypatch.setattr(validator, "load_ohlcv", lambda *args, **kwargs: frame)
    packet = validator.build_technical_packet(
        "ABC", "2026-05-20", indicators=["z_score", "mfi", "vwma"]
    )
    assert all(
        item["value"] is None and item["missing_reason"] for item in packet["indicators"].values()
    )
    early = validator.build_technical_packet(
        "ABC", "2026-04-01", indicators=["td_9", "obv", "supertrend"]
    )
    assert all(
        item["value"] is None and item["missing_reason"] for item in early["indicators"].values()
    )


def test_supplemental_python_calculation_bypasses_configured_remote_indicator(monkeypatch):
    from ta_skills import tools

    def disallow_remote(*args):
        pytest.fail("requested local computation attempted vendor routing")

    monkeypatch.setattr(tools, "route_to_vendor", disallow_remote)
    calls = []

    def calculate(*args):
        calls.append(args)
        return "local calculation"

    monkeypatch.setattr(tools, "get_stock_stats_indicators_window", calculate)
    result = call_tool(
        "get_indicators",
        "ABC",
        "2026-03-11",
        curr_date="2099-12-31",
        indicator="z_score",
        calculation="python",
    )
    assert result == "local calculation"
    assert calls == [("ABC", "z_score", "2026-03-11", 30)]
