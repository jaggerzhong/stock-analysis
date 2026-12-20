"""Overlapping forecast-origin checks for March, June and September closes.

Each origin month has its own panel. The horizons overlap each other and the
December analysis, so the three panels are never pooled or treated as holdouts.
"""

from statistics import mean

from analysis import v27_model
from analysis.forward_earnings import numeric, positive
from analysis.v27_balances import supplement
from harness.v2_forecasts import first_reports
from harness.v26_outcomes import _actual
from harness.v27_outcomes import YEARS
from harness.v28_outcomes import _group

MONTHS = ("03", "06", "09")


def _path(model, years):
    result = {}
    for case in ("base", "upper"):
        sales, op = model[case][f"sales{years}"], model[case][f"op{years}"]
        if not positive(sales) or not numeric(op):
            raise ValueError("Invalid seasonal operating forecast")
        result[case + "_sales"] = sales
        result[case + "_op"] = op
    return result


def _paired(history, dates, symbol, guides, forecast):
    for day in dates:
        price = history.price(symbol, day)
        if not positive(price):
            continue
        data = supplement(history, history.inputs(symbol, day))
        old = v27_model.study(data, price, guides)
        new = forecast(data, price, guides)
        if old["status"] != "ok" or new["status"] != "ok":
            continue
        qs = data["qs"]
        flat = {
            "flat_sales": 4 * mean(q["revenue"] for q in qs),
            "flat_op": 4 * mean(q["operating"] for q in qs),
        }
        for years in YEARS:
            yield day, qs[0]["end"], years, flat, _path(old, years), _path(new, years)


def evaluate(history, guides, forecast):
    """Score only forecasts with the same issuer, origin and four first reports."""
    dates = sorted({d for d in history.months if d[5:7] in MONTHS and d <= history.end})
    panels = {m: {str(n): [] for n in YEARS} for m in MONTHS}
    for symbol in sorted(history.symbols):
        pairs = list(_paired(history, dates, symbol, guides, forecast))
        if not pairs:
            continue
        reports = first_reports(history.cache, symbol, history.end)
        seen = set()
        for day, end, years, flat, old, new in pairs:
            actual = _actual(end, years, day, reports, history.end)
            if actual["outcome"] != "reported":
                continue
            month = day[5:7]
            key = (month, years, actual["actual_ends"][-1])
            if key in seen:
                continue
            seen.add(key)
            common = {"symbol": symbol, **flat, **actual}
            panels[month][str(years)].append(
                {**common, **new, "v27": {**common, **old}}
            )
    return {
        month: {n: _group(rows) for n, rows in horizons.items()}
        for month, horizons in panels.items()
    }
