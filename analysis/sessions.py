"""Trading-date checks shared by quote and regular-close analysis."""

from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo
import json
import math

from analysis.longbridge_data import number

# Regular open, regular close and early close in exchange-local wall time.
SESSIONS = {
    "US": ("America/New_York", 930, 1600, 1300),
    "HK": ("Asia/Hong_Kong", 930, 1610, 1210),  # include random closing auction
    "SH": ("Asia/Shanghai", 930, 1500, 1130),
    "SZ": ("Asia/Shanghai", 930, 1500, 1130),
    "SG": ("Asia/Singapore", 900, 1700, 1200),
}


@lru_cache(maxsize=32)
def calendar(market, day):
    from analysis.analyze import LongbridgeDataFetcher

    raw = LongbridgeDataFetcher.run_command(
        [
            "longbridge",
            "trading",
            "days",
            market,
            "--start",
            str(day - timedelta(days=21)),
            "--end",
            str(day),
            "--format",
            "json",
        ]
    )
    try:
        data = json.loads(raw or "{}")
        normal = {date.fromisoformat(d): False for d in data["trading_days"]}
        normal.update({date.fromisoformat(d): True for d in data["half_trading_days"]})
        return normal
    except (ValueError, TypeError, KeyError):
        return {}


def session_day(symbol, row):
    """UTC instants for Asian daily bars can fall on the previous UTC date."""
    stamp = str(row.get("time", ""))
    market = symbol.rsplit(".", 1)[-1]
    if market in SESSIONS and len(stamp) > 10:
        try:
            instant = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if instant.tzinfo:
                return instant.astimezone(ZoneInfo(SESSIONS[market][0])).date().isoformat()
        except ValueError:
            return ""
    return stamp[:10]


def quote_warning(symbol, quote, bars, now=None):
    market = symbol.rsplit(".", 1)[-1]
    if market not in SESSIONS:
        return "Exchange calendar not supported"
    zone, opening, close, early = SESSIONS[market]
    local = (now or datetime.now(ZoneInfo(zone))).astimezone(ZoneInfo(zone))
    day = local.date()
    schedule = calendar(market, day)
    hhmm = local.hour * 100 + local.minute
    is_close = quote.get("price_source") == "regular_session_close"
    cutoff = (early if schedule.get(day) else close) if is_close else opening
    expected = max(
        (d for d in schedule if d < day or (d == day and hhmm >= cutoff)), default=None
    )
    if not expected:
        return "Exchange calendar unavailable"
    last = number(quote.get("last")) or number(quote.get("last_done"))
    if not last or last < 0:
        return "Live price missing; K-line fallback is diagnostic only"
    dates = [session_day(symbol, b) for b in bars]
    if not dates or dates[-1] != str(expected) or dates != sorted(set(dates)):
        return f"Stale or unordered K-line history; expected {expected}"
    if quote.get("price_date") and quote["price_date"] != str(expected):
        return f"Quote does not match session {expected}"
    if quote.get("status", quote.get("trade_status")) not in (
        None,
        "Normal",
        "normal",
        0,
    ):
        return "Abnormal trading status"
    opened = expected == day and hhmm < (early if schedule[day] else close)
    stamp = quote.get("timestamp")
    if stamp:
        try:
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            if not parsed.tzinfo or parsed.astimezone(local.tzinfo).date() != expected:
                return "Quote timestamp does not match trading day"
            if opened and not 0 <= (local - parsed).total_seconds() <= 300:
                return "Intraday quote outside five-minute freshness window"
        except ValueError:
            return "Invalid quote timestamp"
    if opened and not stamp:
        return "Unverified intraday quote timestamp"
    if not opened and not math.isclose(
        last, number(bars[-1].get("close")) or 0, abs_tol=0.0001
    ):
        return "Quote disagrees with the latest completed close"
    return None
