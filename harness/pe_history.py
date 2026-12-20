"""Recover a missing issuer P/E group without changing V1 pricing checks."""

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from analysis.longbridge_data import number
from analysis.sessions import SESSIONS


def _metrics(payload, section):
    group = payload.get(section)
    metrics = group.get("metrics") if isinstance(group, dict) else None
    return metrics if isinstance(metrics, dict) else {}


def _current(pe):
    # The last chart point is a period observation, not today's P/E.
    text = re.sub(r"<[^>]+>", "", pe["desc"]).strip()
    match = re.match(
        r"^(?:The current P/E ratio is\s+|当前市盈率\s*)(\d+(?:\.\d+)?)\s*[,，]",
        text,
        re.IGNORECASE,
    )
    return number(match[1]) if match else None


def _check_series(rows, symbol, price_date):
    if not isinstance(rows, list) or not rows:
        raise ValueError("missing series")
    last = 0
    for row in rows:
        stamp = int(row["timestamp"])
        if (
            stamp <= last
            or isinstance(row["value"], bool)
            or number(row["value"]) is None
        ):
            raise ValueError("invalid series")
        last = stamp
    if price_date:
        zone = ZoneInfo(SESSIONS[symbol.rsplit(".", 1)[1]][0])
        day = datetime.fromtimestamp(last, zone).date()
        cutoff = date.fromisoformat(price_date)
        # The provider uses the first day of a month, week or session.
        if day > cutoff or (cutoff - day).days > 31:
            raise ValueError("out-of-period series")


def supplement_pe(symbol, valuation_data, reader, price_date=None):
    """Return a valuation view and optional provenance for one symbol.

    The history endpoint need not echo the ticker. A replay reader must index
    by the complete original command, never by a shared last response.
    """
    data = valuation_data or {}
    overview, history = _metrics(data, "overview"), _metrics(data, "history")
    if "pe" in overview or "pe" in history:
        return data, None  # Never overwrite a supplied or conflicting P/E.
    args = ("valuation", symbol, "--history", "--indicator", "pe", "--range", "5")
    evidence = {
        "command": list(args),
        "price_date": price_date,
        "status": "unavailable",
    }
    try:
        raw = reader(*args)
        if not isinstance(raw, dict) or raw.get("error"):
            return data, evidence
        evidence["status"] = "invalid"
        pe = raw["metrics"]["pe"]
        if raw["range"] != 5 or any(
            obj.get("symbol", symbol) != symbol for obj in (data, raw, pe)
        ):
            return data, evidence
        current = _current(pe)
        median = number(pe["median"])
        if isinstance(pe["median"], bool) or not current or not median or median <= 0:
            return data, evidence
        _check_series(pe["list"], symbol, price_date)
    except (
        AttributeError,
        IndexError,
        KeyError,
        OSError,
        OverflowError,
        TypeError,
        ValueError,
    ):
        return data, evidence
    evidence.update(status="available", current=current, median=median, response=raw)
    # Reuse the original earnings_check for the four-quarter EPS, currency,
    # price tolerance and unadjusted median. The chart has no pricing vote.
    return {
        **data,
        "overview": {"metrics": {**overview, "pe": {"metric": f"{current}x"}}},
        "history": {"metrics": {**history, "pe": pe}, "range": 5},
    }, evidence
