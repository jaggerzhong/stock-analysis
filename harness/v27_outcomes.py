"""Check V2.7 December forecasts against the first reported fiscal outcomes.

Values are USD millions. Each horizon starts at the latest known quarter end.
Flat means holding the annualized starting sales and operating income constant.
Only the full_ttm subset always has four reported starting quarters.
"""

from statistics import mean

from analysis.forward_earnings import positive
from analysis.v27_balances import supplement
from analysis.v27_model import study
from harness.v2_forecasts import first_reports
from harness.v26_outcomes import _actual, _summary

YEARS = (3, 5)


def _forecasts(history, guides, symbol, dates):
    for day in dates:
        price = history.price(symbol, day)
        if not positive(price):
            continue
        data = supplement(history, history.inputs(symbol, day))
        model = study(data, price, guides)
        qs = data["qs"]
        for years in YEARS:
            row = {
                "symbol": symbol,
                "day": day,
                "years": years,
                "status": model["status"],
                "quarters": len(qs),
                "end": qs[0]["end"] if qs else None,
            }
            if model["status"] != "ok":
                yield {**row, "outcome": "unavailable"}
                continue
            row.update(
                flat_sales=4 * mean(q["revenue"] for q in qs),
                flat_op=4 * mean(q["operating"] for q in qs),
            )
            # Read the same transitional margins used by the discounted cash flows.
            for case in ("base", "upper"):
                row[case + "_sales"] = model[case][f"sales{years}"]
                row[case + "_op"] = model[case][f"op{years}"]
                row[case + "_eps_proxy"] = model[case][f"eps{years}"]
            yield row


def _score(row, reports, cutoff, seen):
    years = row["years"]
    row.update(_actual(row["end"], years, row["day"], reports, cutoff))
    if row["outcome"] != "reported":
        return
    key = (row["symbol"], years, row["actual_ends"][-1])
    if key in seen:
        row["outcome"] = "duplicate"
        return
    seen.add(key)
    for case in ("base", "upper", "flat"):
        row[case + "_sales_ape"] = abs(row[case + "_sales"] / row["actual_sales"] - 1)
        row[case + "_op_ae_over_sales"] = (
            abs(row[case + "_op"] - row["actual_op"]) / row["actual_sales"]
        )


def evaluate(history, guides):
    """Keep missing forecasts and pending reports outside all paired errors."""
    dates = sorted({d for d in history.months if d[5:7] == "12" and d <= history.end})
    rows = []
    for symbol in sorted(history.symbols):
        forecasts = list(_forecasts(history, guides, symbol, dates))
        reports = first_reports(history.cache, symbol, history.end)
        seen = set()
        for row in forecasts:
            if row["status"] == "ok":
                _score(row, reports, history.end, seen)
        rows.extend(forecasts)
    summary = {}
    for years in YEARS:
        sample = [r for r in rows if r["years"] == years]
        matched = [r for r in sample if r["outcome"] == "reported"]
        summary[str(years)] = {
            **_summary(sample),
            "reported": len(matched),
            "base_beats_flat_sales": sum(
                r["base_sales_ape"] < r["flat_sales_ape"] for r in matched
            ),
        }
    return {"cutoff": history.end, "rows": rows, "summary": summary}
