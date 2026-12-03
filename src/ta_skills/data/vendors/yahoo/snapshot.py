"""Deterministic market-data verification snapshot.

The market analyst is an LLM that can confabulate exact numbers — citing a
Bollinger band or a "historically validated bounce" that the underlying data
doesn't support (#830). This module computes a ground-truth snapshot (latest
OHLCV row on or before the analysis date, common indicators, recent closes)
the analyst is told to treat as the source of truth for any exact numeric
claim. Deterministic, no LLM involved.
"""

from __future__ import annotations

from collections.abc import Iterable
from math import isfinite

import pandas as pd
from stockstats import StockDataFrame, dft_windows, wrap

from ta_skills.data.errors import NoMarketDataError
from ta_skills.data.indicator_registry import (
    effective_params,
    get_spec,
    resolve_column,
    snapshot_indicators,
)
from ta_skills.data.indicators import compute_obv, compute_td_setup, compute_zscore
from ta_skills.data.symbols import normalize_symbol
from ta_skills.data.vendors.yahoo.ohlcv import _clean_dataframe, load_ohlcv

# A fixed, common indicator set so the snapshot is the same shape every run. The
# indicator registry (``in_snapshot``) is its single source of truth.
DEFAULT_SNAPSHOT_INDICATORS: tuple[str, ...] = snapshot_indicators()


def _verified_rows(symbol: str, as_of_date: str) -> pd.DataFrame:
    """OHLCV on or before as_of_date, date-sorted. Raises NoMarketDataError if nothing usable.

    ``load_ohlcv`` already normalizes the Date column and filters out
    look-ahead rows, but we re-apply the cutoff defensively — this is a
    verification path, so it must not trust its input to be pre-filtered.
    """
    # As reported: this snapshot is quoted by the agents as exact prices, so a
    # gap-filled cell would put the previous session's number under this date.
    data = load_ohlcv(symbol, as_of_date, fill_gaps=False)
    if data is None or data.empty:
        raise NoMarketDataError(symbol, normalize_symbol(symbol), "no price rows")

    df = _clean_dataframe(data.copy()).reindex(columns=["Date", *_OHLCV])
    df = df.replace([float("inf"), float("-inf")], float("nan")).dropna(subset=["Close"])
    df = df.loc[df["Date"] <= pd.Timestamp(as_of_date)].sort_values("Date", kind="stable")
    df = df.drop_duplicates("Date", keep="last").reset_index(drop=True)
    if df.empty:
        raise NoMarketDataError(
            symbol, normalize_symbol(symbol), f"no price rows on or before {as_of_date}"
        )
    return df


def _fmt(value) -> str:
    if value is None or pd.isna(value):
        return "N/A"
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int,)):
        return str(value)
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


_OHLCV = ("Open", "High", "Low", "Close", "Volume")
_PRICE_UNIT = "instrument quote units"
_OSCILLATORS = {"adx", "pdi", "mdi", "rsi", "stochrsi", "mfi", "kdjk", "kdjd", "kdjj"}
_UNITS = {
    **dict.fromkeys(_OSCILLATORS, "index points"),
    "td_9": "signed setup count",
    "z_score": "standard deviations",
    "obv": "vendor-reported volume units",
}


def _requirements(name: str, params: dict) -> tuple[tuple[str, ...], int]:
    """Minimum complete daily observations before publishing a latest indicator."""
    fields = ("Close",)
    if name in {"mfi", "vwma"}:
        fields = ("Close", "High", "Low", "Volume")
    elif name in {"adx", "pdi", "mdi", "atr", "kdjk", "kdjd", "kdjj", "supertrend"}:
        fields = ("Close", "High", "Low")
    elif name == "obv":
        fields = ("Close", "Volume")
    window = int(params.get("window", 1))
    if window < 1:
        raise ValueError("window must be positive")
    if name.startswith("macd"):
        short, long, signal = map(int, dft_windows("macd").split(","))
        params.update(fast=short, slow=long, signal=signal)
        window = long if name == "macd" else long + signal - 1
    elif name == "adx":
        params.update(direction_window=StockDataFrame.DX_SMMA, smoothing=StockDataFrame.ADX_EMA)
        window = params["direction_window"] + params["smoothing"]
    elif name in {"mfi", "rsi", "pdi", "mdi", "atr", "supertrend"}:
        window += 1  # each change/true range needs the prior session
    elif name == "stochrsi":
        window *= 2  # a window of RSI readings, each based on period-to-period changes
    elif name == "td_9":
        window = 5  # compare today's close with the one four sessions earlier
    elif name == "obv":
        window = 2  # first close only establishes the cumulative-volume baseline
    return fields, window


def _latest_value(name, params, bars, stock) -> float:
    if name == "td_9":
        return float(compute_td_setup(bars["Close"]).iloc[-1])
    if name == "obv":
        params["base_date"] = bars["Date"].iloc[0].date().isoformat()
        return float(compute_obv(bars).iloc[-1])
    if name == "z_score":
        window = params["window"]
        if not bars["Close"].tail(window).std() > 0:
            return float("nan")
        return float(compute_zscore(bars["Close"], window).iloc[-1])
    if name == "supertrend":
        # This daily packet reports the line. The existing tiered tool also reports direction.
        return float(stock[f"supertrend_{params['window']}"].iloc[-1])
    if name in {"mfi", "vwma"} and not bars["Volume"].tail(params["window"]).gt(0).any():
        return float("nan")
    column = resolve_column(name, params)
    return float(stock[column].iloc[-1]) * get_spec(name).scale


def build_technical_packet(
    symbol: str,
    as_of_date: str,
    look_back_days: int = 30,
    indicators: Iterable[str] | None = None,
) -> dict:
    """Batch daily indicators from one cutoff-filtered, unfilled OHLCV frame."""
    df = _verified_rows(symbol, as_of_date)
    latest = df.iloc[-1]
    recent = df.tail(max(1, min(int(look_back_days), 30)))
    readings = {}
    frames = {}
    for name in indicators or DEFAULT_SNAPSHOT_INDICATORS:
        params = {}
        value = reason = None
        try:
            params = effective_params(name)
            fields, minimum = _requirements(name, params)
            if fields not in frames:
                # A missing high, low or volume must not silently become a usable
                # input to an oscillator. Close-only averages can still be computed.
                gaps = df[list(fields)].isna().any(axis=1)
                start = gaps[gaps].index[-1] + 1 if gaps.any() else 0
                bars = df.iloc[start:]
                frames[fields] = bars, wrap(bars.copy())
            bars, stock = frames[fields]
            if len(bars) < minimum:
                reason = f"requires {minimum} consecutive complete bars ({', '.join(fields)}); have {len(bars)}"
            else:
                number = _latest_value(name, params, bars, stock)
                if isfinite(number):
                    value = number
                else:
                    reason = "undefined for the supplied observations"
        except (ValueError, KeyError, TypeError, IndexError, ZeroDivisionError) as exc:
            reason = str(exc)
        readings[name] = {
            "value": value,
            "unit": _UNITS.get(name, _PRICE_UNIT),
            "parameters": params,
            "missing_reason": reason,
        }
    return {
        "source": "Yahoo Finance via yfinance",
        "symbol": symbol.upper(),
        "provider_symbol": normalize_symbol(symbol),
        "as_of": as_of_date,
        "session_date": latest["Date"].date().isoformat(),
        "timeframe": "daily",
        "adjustment": "Vendor-adjusted daily OHLC (auto_adjust=True); historical adjustments reflect the vendor's available vintage.",
        "price_unit": _PRICE_UNIT,
        "volume_unit": "vendor-reported volume units",
        "ohlcv": {k: None if pd.isna(latest[k]) else float(latest[k]) for k in _OHLCV},
        "indicators": readings,
        "recent_closes": [
            {"date": row.Date.date().isoformat(), "close": float(row.Close)}
            for row in recent.itertuples()
        ],
    }


def build_verified_market_snapshot(
    symbol: str,
    as_of_date: str,
    look_back_days: int = 30,
    indicators: Iterable[str] | None = None,
) -> str:
    """Render the same technical packet that the market analyst and graph skills consume."""
    return render_technical_packet(
        build_technical_packet(symbol, as_of_date, look_back_days, indicators)
    )


def render_technical_packet(packet: dict) -> str:
    """Human-readable view of a captured technical packet. Never fetches fresh data."""
    lines = [
        f"## Verified market data snapshot for {packet['symbol']}",
        "",
        f"- Requested analysis date: {packet['as_of']}",
        f"- Latest trading row used: {packet['session_date']}",
        f"- Source: {packet['source']}. {packet['adjustment']}",
        "- Rows after the requested analysis date are excluded before verification.",
        "",
        "### Latest verified OHLCV row",
        "",
        "| Field | Value |",
        "|---|---:|",
    ]
    for field, value in packet["ohlcv"].items():
        lines.append(f"| {field} | {_fmt(value)} |")

    lines += [
        "",
        "### Verified technical indicators (latest row)",
        "",
        "| Indicator | Value | Unit |",
        "|---|---:|---|",
    ]
    for name, reading in packet["indicators"].items():
        value = _fmt(reading["value"])
        if reading["missing_reason"]:
            value += f" ({reading['missing_reason']})"
        lines.append(f"| {name} | {value} | {reading['unit']} |")
    recent = packet["recent_closes"]
    lines += [
        "",
        f"### Recent verified closes (last {len(recent)} rows)",
        "",
        "| Date | Close |",
        "|---|---:|",
    ]
    for row in recent:
        lines.append(f"| {row['date']} | {_fmt(row['close'])} |")
    lines += [
        "",
        "Use this snapshot as the source of truth for exact OHLCV, price-level, "
        "and indicator-value claims. If another tool output conflicts with it, "
        "flag the discrepancy rather than inventing a reconciled number. Do not "
        "claim historical validation, support/resistance bounces, or exact "
        "percentage moves unless directly supported by tool output with concrete "
        "dates and prices.",
    ]
    return "\n".join(lines)
