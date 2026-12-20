"""Supplementary tests after the initial V2.6 evaluation. Never trigger orders."""

from math import ceil
from statistics import mean

from analysis.v25_delivery import valid
from analysis.v26_selection import target


def relative(rows):
    """Keep all price feedback out of earnings. Ties receive the same midrank."""
    if len({x["asof"] for x in rows}) != 1:
        raise ValueError("Mixed research dates")
    gaps = {
        x["symbol"]: (x["gap3"] + x["gap5"]) / 2
        for x in rows
        if x["model"].get("quality") == "full"
        and valid(x.get("gap3"))
        and valid(x.get("gap5"))
    }
    signals = []
    for x in rows:
        s = x["symbol"]
        score = 0.0
        rank = None
        if len(gaps) >= 4 and s in gaps:
            rank = (
                sum(y < gaps[s] for y in gaps.values())
                - sum(y > gaps[s] for y in gaps.values())
            ) / (len(gaps) - 1)
            quality = x["execution_score"]
            score = 0.45 * quality + 0.55 * rank
            if min(rank, quality) <= 0:
                score = min(score, 0.0)
        signals.append({"symbol": s, "score": score, "rank": rank})
    return target(signals, "score"), {x["symbol"]: x["rank"] for x in signals}


def stress_limit(rows, day, symbol, years, sales, op):
    """Use only previously published forecast errors, excluding this company."""
    items = [
        r
        for r in rows
        if r["symbol"] != symbol
        and r["years"] == years
        and r["quarters"] == 4
        and r["outcome"] == "reported"
        and max(r["actual_filed"]) < day
    ]
    names = len({r["symbol"] for r in items})
    base = {"seen": len(items), "issuers": names, "stress_op": None}
    if names < 5 or len(items) < 12:
        return base
    values = sorted((r["actual_op"] - r["upper_op"]) / r["upper_sales"] for r in items)
    change = max(0.0, values[ceil(0.80 * len(values)) - 1])
    return {**base, "uplift": change, "stress_op": min(sales, op + sales * change)}


def calibration(fundamentals, current):
    rows = fundamentals["rows"]
    scores = {}
    for n in (3, 5):
        for row in rows:
            if row["outcome"] == "reported" and row["years"] == n:
                row.update(
                    stress_limit(
                        rows,
                        row["day"],
                        row["symbol"],
                        n,
                        row["upper_sales"],
                        row["upper_op"],
                    )
                )
        paired = [r for r in rows if r["years"] == n and r.get("stress_op") is not None]
        scores[str(n)] = {
            "n": len(paired),
            "companies": len({r["symbol"] for r in paired}),
            "above_initial": sum(r["actual_op"] > r["upper_op"] for r in paired),
            "above_stress": sum(r["actual_op"] > r["stress_op"] for r in paired),
            "mean_uplift": mean(r["uplift"] for r in paired) if paired else None,
        }
        for x in current["rows"]:
            path = x["model"]["horizons"].get(str(n))
            if path:
                sales = path["upper_sales"]
                path.update(
                    stress_limit(
                        rows,
                        x["asof"],
                        x["symbol"],
                        n,
                        sales,
                        sales * path["upper_margin"],
                    )
                )
    return scores
