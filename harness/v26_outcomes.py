"""December vintage tests for V2.6 revenue and operating income, in USD millions.

The forecast clock starts at the latest reported fiscal quarter. Actual EPS is
not inferred from operating income. Each horizon is evaluated independently.
"""

from calendar import monthrange
from collections import Counter
from datetime import date
from statistics import mean

from analysis.forward_earnings import age, numeric, positive
from analysis.v26_ceiling import ceiling
from harness.v2_forecasts import first_reports, score


def _shift(end, quarters):
    d = date.fromisoformat(end)
    y, m = divmod(d.month - 1 + quarters * 3, 12)
    year = d.year + y
    return date(year, m + 1, min(d.day, monthrange(year, m + 1)[1])).isoformat()


def _actual(end, years, day, reports, cutoff):
    """Match four individual fiscal quarters, allowing for 52/53-week calendars."""
    target = _shift(end, years * 4)
    pending = {"outcome": "pending", "target": target}
    gap = {"outcome": "gap", "target": target}
    if age(target, cutoff) > 14:
        return pending
    selected = []
    for offset in range(years * 4 - 3, years * 4 + 1):
        expected = _shift(end, offset)
        hits = [
            q
            for q in reports
            if q["filed"] <= cutoff and abs(age(q["end"], expected)) <= 14
        ]
        if not hits:
            # Quarter-end grace covers late annual reports. A missing older
            # observation cannot be replaced by an adjacent quarter.
            return pending if age(cutoff, expected) <= 90 else gap
        if len(hits) != 1:
            return gap
        q = hits[0]
        if not (
            day < q["end"] < q["filed"]
            and positive(q.get("revenue"))
            and numeric(q.get("operating"))
        ):
            return gap
        if selected:
            prev = selected[-1]["end"]
            if not 80 <= age(q["end"], prev) <= 102:
                return gap
            if q.get("start") and age(q["start"], prev) != 1:
                return gap
        if q.get("start") and not 80 <= age(q["end"], q["start"]) + 1 <= 102:
            return gap
        selected.append(q)
    return {
        "outcome": "reported",
        "target": target,
        "actual_sales": sum(q["revenue"] for q in selected),
        "actual_op": sum(q["operating"] for q in selected),
        "actual_ends": [q["end"] for q in selected],
        "actual_filed": [q["filed"] for q in selected],
        "actual_sources": [q["source"] for q in selected],
    }


def _metrics(sample):
    return {
        "n": len(sample),
        "companies": len({r["symbol"] for r in sample}),
        "above_upper_sales": sum(r["actual_sales"] > r["upper_sales"] for r in sample),
        "above_upper_op": sum(r["actual_op"] > r["upper_op"] for r in sample),
        "base_beats_flat_op": sum(
            abs(r["base_op"] - r["actual_op"]) < abs(r["flat_op"] - r["actual_op"])
            for r in sample
        ),
        **{
            k: score(sample, k) if sample else {"n": 0}
            for k in ("base", "upper", "flat")
        },
    }


def _summary(rows):
    counts = Counter(r["outcome"] for r in rows)
    matched = [r for r in rows if r["outcome"] == "reported"]
    return {
        **_metrics(matched),
        "total": len(rows),
        "pending": counts["pending"],
        "gap": counts["gap"],
        "duplicates": counts["duplicate"],
        "unavailable": counts["unavailable"],
        "full_ttm": _metrics([r for r in matched if r["quarters"] == 4]),
    }


def evaluate(history):
    """Score each priced December close against first filings only."""
    years = ("3", "5")
    rows = []
    seen = set()
    months = sorted({d for d in history.months if d[5:7] == "12" and d <= history.end})
    for s in sorted(history.symbols):
        reports = first_reports(history.cache, s, history.end)
        for d in months:
            price = history.price(s, d)
            if not positive(price):
                continue
            inputs = history.inputs(s, d)
            model = ceiling(inputs, price)
            qs = inputs["qs"]
            for n in years:
                row = {
                    "symbol": s,
                    "day": d,
                    "years": int(n),
                    "status": model["status"],
                    "quarters": len(qs),
                    "end": qs[0]["end"] if qs else None,
                }
                rows.append(row)
                path = model["horizons"].get(n)
                if not path:
                    row.update(outcome="unavailable")
                    continue
                row.update(
                    flat_sales=4 * mean(q["revenue"] for q in qs),
                    flat_op=4 * mean(q["operating"] for q in qs),
                )
                for k in ("base", "upper"):
                    row[k + "_sales"] = path[k + "_sales"]
                    row[k + "_op"] = path[k + "_sales"] * path[k + "_margin"]
                    row[k + "_eps_proxy"] = path.get(k + "_eps")
                row.update(_actual(row["end"], int(n), d, reports, history.end))
                if row["outcome"] != "reported":
                    continue
                key = (s, n, row["actual_ends"][-1])
                if key in seen:
                    row["outcome"] = "duplicate"
                    continue
                seen.add(key)
                for k in ("base", "upper", "flat"):
                    row[k + "_sales_ape"] = abs(
                        row[k + "_sales"] / row["actual_sales"] - 1
                    )
                    row[k + "_op_ae_over_sales"] = (
                        abs(row[k + "_op"] - row["actual_op"]) / row["actual_sales"]
                    )
    return {
        "rows": rows,
        "summary": {
            n: _summary([r for r in rows if r["years"] == int(n)]) for n in years
        },
    }
