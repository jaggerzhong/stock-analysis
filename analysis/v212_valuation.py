"""Research bridge from frozen V2.11 operating evidence. USD millions, shares in millions.

No market quote, outcome, broker state or per-company target enters the projections.
"""

from math import fsum, isfinite

from analysis.v2_model import PROFILES
from analysis.v26_ceiling import SECTORS, TAX
from analysis.v27_model import EXCLUDED

MAX_RATIO = 1 / 0.55
STEADY = 0.025
GROWTH = {
    "fabless": 0.40,
    "cloud": 0.25,
    "memory": 0.30,
    "hardware": 0.25,
    "electrical": 0.30,
    "power": 0.12,
}
MARGIN = {"fabless": 0.55, "cloud": 0.45, "memory": 0.20}
EXCESS_ROIC = {
    "fabless": 0.10,
    "cloud": 0.08,
    "memory": 0.02,
    "hardware": 0.06,
    "electrical": 0.05,
    "power": 0.01,
}


def _number(x):
    return type(x) in (float, int) and isfinite(x)


def ratio(a, b):
    if not all(_number(x) and x > 0 for x in (a, b)):
        raise ValueError("Cannot compare nonpositive values")
    return max(a / b, b / a)


def _project(r, sales, gap, shift, *, steps=None, margin5=None, hurdle=0.0):
    """Common FCFF calculation. Optional explicit five-year sales path, no price input."""
    sector = SECTORS[r["symbol"]]
    inputs = r["assumptions"]
    growth = (
        min(GROWTH[sector], (inputs["first_growth"] + r["base"]["growth"]) / 2)
        + shift * 0.05
    )
    target = PROFILES[r["symbol"]]["growth"][1]
    start = r["reported_margin"]
    normal = (
        min(
            start + 0.02,
            r["base"]["op5"] / r["base"]["sales5"],
            MARGIN.get(sector, 1.0),
        )
        + shift * 0.02
    )
    if steps is not None:
        if len(steps) != 5 or not all(_number(x) and -1 < x < 1 for x in steps):
            raise ValueError("Invalid five-year path")
        growth, target = steps[0], steps[-1]
    if margin5 is not None:
        if not _number(margin5) or not -1 < margin5 < 1:
            raise ValueError("Invalid margin")
        normal = margin5
    rate = r["discount"] - shift * 0.01 + hurdle
    if not STEADY < rate < 1 or not -1 < growth < 1:
        raise ValueError("Unsupported growth or discount rate")
    discount = (1 + rate) * (1 + inputs["dilution"])
    limit = 3 if sector == "memory" else 5
    cash = []
    result = {"rate": rate, "margin5": normal, "growth1": growth}
    for year in range(1, 11):
        g = (
            growth + (target - growth) * (year - 1) / 4
            if year <= 5
            else target + (STEADY - target) * (year - 5) / 5
        )
        if steps is not None and year <= 5:
            g = steps[year - 1]
        margin = start + (normal - start) * min(1, year / limit)
        prev = sales
        sales *= 1 + g
        # Recent cash shortfall is a temporary floor, not a second capex deduction.
        invest = max(
            (sales - prev) / inputs["sales_to_capital"],
            sales * gap * max(0, (3 - year) / 2),
        )
        fcff = sales * margin * (1 - TAX) - invest
        cash.append(fcff / discount**year)
        if year in (1, 3, 5):
            result.update(
                {
                    f"sales{year}": sales,
                    f"op{year}": sales * margin,
                    f"investment{year}": invest,
                    f"fcff{year}": fcff,
                }
            )
    roic = r["discount"] + EXCESS_ROIC[sector]
    terminal = (
        sales
        * (1 + STEADY)
        * normal
        * (1 - TAX)
        * (1 - STEADY / roic)
        / (rate - STEADY)
        / discount**10
    )
    ev = fsum(cash) + terminal
    return {
        **result,
        "terminal_roic": roic,
        "terminal_share": terminal / ev if ev > 0 else None,
        "value": (ev - r["debt"]) / r["shares"],
    }


def research_entry(r, center, spread, conversion, *, adaptive):
    """The veto is applied to V2.12 only by the caller. Isolate the width effect."""
    margin = PROFILES[r["symbol"]]["margin"]
    relief = 0.0
    if (
        adaptive
        and SECTORS[r["symbol"]] != "memory"
        and spread <= 1.5
        and (r.get("drivers") or {}).get("mode") == "anchored"
        and r["execution_score"] > 0
        and r["positive_cash"] >= 3
        and r["cash_periods"] == 4
        and conversion > 0
    ):
        relief = min(
            margin - 0.10,
            0.10 if r["positive_cash"] == 4 and conversion >= 0.70 else 0.05,
        )
    low, high = [round(center * f, 2) for f in (1 - margin - 0.1, 1 - margin + relief)]
    return ([low, high] if high > low > 0 else None), relief


def estimate(r, fcf_ttm):
    """Use only complete, profitable TTM cohorts. Leave incomplete cases to the baseline."""
    s = r["symbol"]
    sector = SECTORS.get(s)
    if (
        s in EXCLUDED
        or sector not in GROWTH
        or r["status"] != "ok"
        or r.get("quality") != "full"
        or fcf_ttm is None
    ):
        return None
    b = r["base"]
    a = r["assumptions"]
    if not all(
        _number(x)
        for x in (
            fcf_ttm,
            r["shares"],
            r["debt"],
            r["reported_margin"],
            r["discount"],
            r["execution_score"],
            b["op5"],
            b["sales5"],
            b["growth"],
            b["value"],
            a["dilution"],
            a["sales_to_capital"],
            a["first_growth"],
        )
    ):
        raise ValueError("Nonfinite evidence")
    if (
        min(
            r["shares"],
            b["sales5"],
            b["value"],
            a["sales_to_capital"],
            1 + b["growth"],
            1 + a["dilution"],
        )
        <= 0
    ):
        raise ValueError("Invalid operating inputs")
    if r["reported_margin"] <= 0 or b["op5"] <= 0 or r["cash_periods"] != 4:
        return None
    # Recover the previously audited four-quarter base, including unrounded CAGR.
    sales = b["sales5"] / (1 + b["growth"]) ** 5
    profit = sales * r["reported_margin"] * (1 - TAX)
    gap = min(0.40, max(0.0, (profit - fcf_ttm) / sales))
    conversion = fcf_ttm / profit
    paths = [_project(r, sales, gap, i) for i in (-1, 0, 1)]
    low, mid, high = [p["value"] for p in paths]
    profile = PROFILES[s]
    # Sector exit multiple on normalized operating earnings (enterprise proxy).
    # The cross-check shares the sector growth target, but excludes the explicit DCF path.
    normal = min(r["reported_margin"], 0.20 if sector == "memory" else 1.0)
    pv = (
        sales
        * normal
        * (1 - TAX)
        * profile["exit_pe"][1]
        * ((1 + profile["growth"][1]) / ((1 + profile["return"]) * (1 + a["dilution"])))
        ** 5
    )
    check = (pv - r["debt"]) / r["shares"]
    if not (0 < mid < high and low < mid and check > 0):
        return None
    spread = ratio(mid, check)
    old_spread = ratio(b["value"], check)
    base_entry, _ = research_entry(r, mid, spread, conversion, adaptive=False)
    entry, relief = research_entry(r, mid, spread, conversion, adaptive=True)
    old_entry, _ = research_entry(r, b["value"], old_spread, conversion, adaptive=False)
    wider, _ = research_entry(r, b["value"], old_spread, conversion, adaptive=True)
    return {
        "version": "2.12",
        "execution": False,
        "sales": sales,
        "fcf_ttm": fcf_ttm,
        "conversion": conversion,
        "cash_gap": gap,
        "base": paths[1],
        "bear": paths[0],
        "bull": paths[2],
        "check": check,
        "old_mid": b["value"],
        "old_spread": old_spread,
        "spread": spread,
        "band": [round(max(0.0, x), 2) for x in (low, mid, high)],
        "old_entry": old_entry,
        "wider_entry": wider,
        "value_entry": base_entry if spread <= MAX_RATIO else None,
        "new_entry": entry if spread <= MAX_RATIO else None,
        # Post-study diagnostic only. Keep it separate from the proposed entry rule.
        "probe_entry": ([entry[0], round(mid, 2)] if relief > 0 else entry)
        if spread <= MAX_RATIO and entry
        else None,
        "relief": relief,
    }
