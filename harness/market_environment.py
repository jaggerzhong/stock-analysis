#!/usr/bin/env python3
"""Generate structured market-environment inputs for the harness."""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR))

from analysis.analyze import LongbridgeDataFetcher
from harness.close_session import closing_quote
from analysis.engine import MarketEnvironmentAnalyzer  # noqa: E402


DEFAULT_MARKET_SYMBOLS = [
    "SPY.US",
    "QQQ.US",
    "RSP.US",
    "SMH.US",
    "XLU.US",
    "XLP.US",
    "HYG.US",
    "JNK.US",
    "UUP.US",  # US dollar ETF proxy when DXY is unavailable
    ".VIX.US",
    "VIXM.US",
]


def run_command(args: list[str]) -> str:
    try:
        return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=30)
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return ""


def parse_market_temp(output: str) -> dict[str, float | str]:
    result: dict[str, float | str] = {}
    for line in output.splitlines():
        match = re.match(r"\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|", line)
        if not match:
            continue
        key = match.group(1).strip().lower()
        value = match.group(2).strip()
        if key in ("field", "-------------"):
            continue
        number = re.search(r"-?\d+(?:\.\d+)?", value)
        if number and key in ("temperature", "valuation", "sentiment"):
            result[key] = float(number.group(0))
        elif key:
            result[key] = value
    return result


def parse_quotes(output: str) -> list[dict[str, Any]]:
    if not output.strip():
        return []
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict) and "quotes" in data:
        data = data["quotes"]
    return data if isinstance(data, list) else []


def to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def quote_change_pct(quote: dict[str, Any]) -> float | None:
    for key in ("change_percentage", "change_rate"):
        value = to_float(quote.get(key))
        if value is not None:
            return value
    last = to_float(quote.get("last") or quote.get("last_done"))
    prev = to_float(quote.get("prev_close") or quote.get("previous_close"))
    if last is not None and prev and prev > 0:
        return (last / prev - 1) * 100
    return None


def quote_last(quote: dict[str, Any]) -> float | None:
    return to_float(quote.get("last") or quote.get("last_done"))


def fetch_quotes(symbols: list[str]) -> dict[str, dict[str, Any]]:
    output = run_command(["longbridge", "quote", *symbols, "--format", "json"])
    return {item["symbol"]: item for item in parse_quotes(output) if item.get("symbol")}


def fetch_kline(symbol: str, days: int = 260, end: date | None = None) -> list[dict[str, Any]]:
    end = end or datetime.now().date()
    start = end - timedelta(days=days * 2)
    output = run_command([
        "longbridge",
        "kline",
        "history",
        symbol,
        "--start",
        start.isoformat(),
        "--end",
        end.isoformat(),
        "--period",
        "day",
        "--session", "intraday", "--adjust", "forward",
        "--format",
        "json",
    ])
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def moving_average(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def trend_from_klines(symbol: str, klines: list[dict[str, Any]]) -> dict[str, Any]:
    closes = [to_float(item.get("close")) for item in klines]
    prices = [value for value in closes if value is not None]
    if not prices:
        return {}
    current = prices[-1]
    ma50 = moving_average(prices, 50)
    ma200 = moving_average(prices, 200)
    result: dict[str, Any] = {
        f"{symbol.lower().split('.')[0]}_last": current,
    }
    prefix = symbol.lower().split(".")[0]
    if ma50:
        result[f"{prefix}_above_50"] = current > ma50
    if ma200:
        result[f"{prefix}_above_200"] = current > ma200
        result[f"{prefix}_200d_deviation_pct"] = round((current / ma200 - 1) * 100, 2)
    return result


def relative_trend(quotes: dict[str, dict[str, Any]], numerator: str, denominator: str) -> str | None:
    n = quote_change_pct(quotes.get(numerator, {}))
    d = quote_change_pct(quotes.get(denominator, {}))
    if n is None or d is None:
        return None
    spread = n - d
    if spread > 0.25:
        return "up"
    if spread < -0.25:
        return "down"
    return "flat"


def index_breadth(output: str) -> tuple[list[float], dict]:
    """Accept the full Longbridge SPX constituent response or mark breadth unavailable."""
    try:
        payload = json.loads(output)
    except ValueError:
        payload = {}
    payload = payload if isinstance(payload, dict) else {}
    rows = payload.get('stocks') or []
    total = payload.get('total')
    changes = {}
    for row in rows:
        symbol = row.get('symbol')
        previous, last = to_float(row.get('prev_close')), to_float(row.get('last_done'))
        if symbol and previous and previous > 0 and last and last > 0 and math.isfinite(last / previous):
            changes[symbol] = (last / previous - 1) * 100
    complete = bool(total and len(changes) == total == len(rows))
    return (list(changes.values()) if complete else [],
            dict(source='Longbridge .SPX.US constituents', reported_total=total,
                 valid_constituents=len(changes), complete=complete))


def generate_environment(watchlist_quotes_path: Path | None = None, price_date: date | None = None, *, market_temp=None) -> dict[str, Any]:
    market_temp = dict(market_temp or LongbridgeDataFetcher.fetch_market_sentiment(market="US"), market="US")
    market_quotes = fetch_quotes([*DEFAULT_MARKET_SYMBOLS, ".SPX.US"])
    watchlist_quotes = parse_quotes(watchlist_quotes_path.read_text()) if watchlist_quotes_path and watchlist_quotes_path.exists() else []
    if price_date:
        watchlist_quotes = [q for q in watchlist_quotes if q.get('price_date') == str(price_date)
                            and q.get('price_source') == 'regular_session_close']
        quotes = {row['symbol']: row for symbol in DEFAULT_MARKET_SYMBOLS if (row := closing_quote(symbol, price_date))}
    else:
        quotes = market_quotes
    trend_data: dict[str, Any] = {}
    for symbol in ("SPY.US", "QQQ.US"):
        history = fetch_kline(symbol, end=price_date)
        if not price_date or (history and history[-1].get('time', '')[:10] == str(price_date)):
            trend_data.update(trend_from_klines(symbol, history))

    breadth_data, breadth_source = index_breadth(run_command(
        ['longbridge', 'constituent', '.SPX.US', '--limit', '600', '--format', 'json']))
    if price_date:
        expected = next((q for q in watchlist_quotes if q.get('symbol') == '.SPX.US'), {})
        market = market_quotes.get('.SPX.US', {})
        matches = all(expected.get(field) is not None and to_float(market.get(field)) is not None
                      and math.isclose(float(expected[field]), float(market[field]), abs_tol=.02)
                      for field in ('last', 'prev_close'))
        if not matches:
            breadth_data = []
            breadth_source.update(complete=False, reason='current SPX snapshot does not match requested close')
        else:
            breadth_source['date_basis'] = 'current constituent snapshot checked against SPX close and previous close'
    watchlist_changes = [value for row in watchlist_quotes if row.get('symbol') not in ('.SPX.US', '.DJI.US', '.IXIC.US')
                         if (value := quote_change_pct(row)) is not None]

    hyg = quote_change_pct(quotes.get("HYG.US", {}))
    dollar = quote_change_pct(quotes.get("UUP.US", {}))
    risk_appetite_data = {
        "qqq_spy": relative_trend(quotes, "QQQ.US", "SPY.US"),
        "smh_spy": relative_trend(quotes, "SMH.US", "SPY.US"),
        "rsp_spy": relative_trend(quotes, "RSP.US", "SPY.US"),
        "xlu_spy": relative_trend(quotes, "XLU.US", "SPY.US"),
        "xlp_spy": relative_trend(quotes, "XLP.US", "SPY.US"),
        "hyg_trend": None if hyg is None else "up" if hyg > 0 else "down" if hyg < 0 else "flat",
    }
    liquidity_data = {
        "dxy_trend": None if dollar is None else "up" if dollar > 0 else "down" if dollar < 0 else "flat",
        "credit_spread_trend": None if hyg is None else "narrowing" if hyg > 0 else "widening" if hyg < 0 else "flat",
    }
    vix = quote_last(quotes.get(".VIX.US", {}))

    assessment = MarketEnvironmentAnalyzer.assess_market_environment(
        vix=vix,
        market_sentiment=to_float(market_temp.get("sentiment")),
        market_valuation=to_float(market_temp.get("valuation")),
        breadth_data=breadth_data,
        trend_data=trend_data,
        risk_appetite_data=risk_appetite_data,
        liquidity_data=liquidity_data,
    )

    return {
        "generated_at": datetime.now().astimezone().isoformat(),
        "price_date": price_date.isoformat() if price_date else None,
        "market_temp_basis": "snapshot at capture",
        "market_temp": market_temp,
        "market_quotes": quotes,
        "inputs": {
            "vix": vix,
            "breadth_data": breadth_data,
            "breadth_source": breadth_source,
            "watchlist_breadth": MarketEnvironmentAnalyzer.analyze_market_breadth(watchlist_changes),
            "trend_data": trend_data,
            "risk_appetite_data": risk_appetite_data,
            "liquidity_data": liquidity_data,
        },
        "assessment": assessment,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate market environment JSON")
    parser.add_argument("--quotes", type=Path, help="Watchlist quotes JSON for breadth")
    parser.add_argument("--price-date", type=date.fromisoformat, help="US regular-session date")
    parser.add_argument("--output", type=Path, required=True, help="Output JSON path")
    args = parser.parse_args()

    result = generate_environment(args.quotes, args.price_date)
    if not result['market_quotes'] and not result['inputs']['trend_data'] and not result['inputs']['breadth_data'] and not any(
            result['market_temp'].get(field) is not None for field in ('temperature', 'sentiment','valuation')):
        parser.exit(1, 'Market environment inputs unavailable.\n')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
