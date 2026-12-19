"""Reconcile close-to-close dollar P&L and attribute a selected drawdown."""

from collections import defaultdict
from datetime import date
from math import fsum, isclose, isfinite
from numbers import Real


def _amount(value):
    if isinstance(value, bool) or not isinstance(value, Real):
        raise TypeError("Expected a numeric NAV or P&L amount")
    if not isfinite(value):
        raise ValueError("Non-finite NAV or P&L amount")
    return float(value)


def attribute(nav, ledger, model, peak, trough):
    """Return signed contributions as fractions of NAV at the peak close.

    Account for every NAV date, including cash days with an empty P&L map.
    The interval excludes the peak close and includes the trough close.
    An initial peak precedes the first observation and has unit value.
    """
    if peak is None and trough is None:
        return []
    if not peak or not trough:
        raise ValueError("Expected both peak and trough dates")

    daily = {}
    for entry in ledger:
        if entry["model"] != model:
            continue
        day = entry["day"]
        if day in daily:
            raise ValueError(f"Duplicate ledger entry for {model} on {day}")
        daily[day] = entry["pnl"]

    closes = {"initial": 1.0}
    last_day, previous = "", 1.0
    pnl = defaultdict(list)
    for row in nav:
        day = row["day"]
        if date.fromisoformat(day).isoformat() != day or day <= last_day:
            raise ValueError("Expected strictly increasing YYYY-MM-DD dates")
        close = _amount(row[model])
        if close <= 0 or day not in daily:
            raise ValueError(
                f"Invalid NAV or missing ledger entry for {model} on {day}"
            )
        amounts = {s: _amount(value) for s, value in daily.pop(day).items()}
        if amounts.get("fees", 0) > 0:
            raise ValueError(f"Positive fees for {model} on {day}")
        if not isclose(
            previous + fsum(amounts.values()), close, rel_tol=1e-11, abs_tol=1e-12
        ):
            raise ValueError(f"Daily P&L mismatch for {model} on {day}")
        if (peak == "initial" or peak < day) and day <= trough:
            for symbol, value in amounts.items():
                pnl[symbol].append(value)
        closes[day] = close
        previous, last_day = close, day

    if daily:
        raise ValueError(f"Ledger dates outside NAV for {model}")
    if (
        peak not in closes
        or trough not in closes
        or trough == "initial"
        or (peak != "initial" and peak >= trough)
    ):
        raise ValueError("Unknown or unordered drawdown endpoints")

    result = [
        {"symbol": s, "contribution": fsum(amounts) / closes[peak]}
        for s, amounts in pnl.items()
    ]
    total = fsum(row["contribution"] for row in result)
    if not isclose(
        total, closes[trough] / closes[peak] - 1, rel_tol=1e-10, abs_tol=1e-11
    ):
        raise ValueError(f"Drawdown attribution mismatch for {model}")
    return sorted(result, key=lambda row: (row["contribution"], row["symbol"]))
