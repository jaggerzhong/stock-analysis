"""V2.8 scenarios. Evidence and finite reinvestment precede any price comparison."""

from math import fsum, prod
from statistics import mean

from analysis.v25_delivery import valid
from analysis.v26_ceiling import GROUPS, INTEREST, TAX, ceiling
from analysis.v27_model import project, required
from analysis.v27_model import study as previous
from analysis.v28_annual import anchor

VERSION = "2.8"


def _clip(value, floor=0.0, cap=1.0):
    return min(cap, max(floor, value))


def _evidence(qs, model, annual):
    """Estimate operating leverage only for material YoY changes in revenue."""
    comparisons = [
        q
        for q in qs
        if valid(q.get("prior_operating"))
        and valid(q.get("prior_revenue"))
        and q["prior_revenue"] > 0
    ]
    if len(comparisons) != 4:
        return None
    breadth = mean(q["revenue"] > q["prior_revenue"] for q in comparisons)
    margin_breadth = mean(
        q["operating"] / q["revenue"] >= q["prior_operating"] / q["prior_revenue"]
        for q in comparisons
    )
    cash = sum(valid(q.get("fcf")) and q["fcf"] > 0 for q in comparisons) / 4
    demand = float(model["confirmed_demand"])
    strength = 0.45 * breadth + 0.25 * margin_breadth + 0.2 * cash + 0.1 * demand
    old_sales = fsum(q["prior_revenue"] for q in comparisons)
    delta = model["annual_sales"] - old_sales
    incremental = None
    if delta >= 0.05 * old_sales:
        incremental = (
            fsum(q["operating"] - q["prior_operating"] for q in comparisons) / delta
        )
    # A 3-point series has one fewer growth interval.
    credibility = (annual["observations"] - 1) / 3
    return {
        "annual": annual,
        "credibility": credibility,
        "sales_breadth": breadth,
        "margin_breadth": margin_breadth,
        "positive_fcf": cash,
        "demand": bool(demand),
        "strength": strength,
        "incremental_margin": incremental,
    }


def _confirmed_credit(trend, inc, m, factor):
    """Additional operating margin limited by both observed EBIT spreads."""
    points = trend.get("sources")
    if inc is None or not points or inc <= m or factor <= 1:
        return 0.0
    start, end = points[0], points[-1]
    change = end["revenue"] - start["revenue"]
    if change < 0.05 * start["revenue"]:
        return 0.0
    through_cycle = (end["operating"] - start["operating"]) / change
    return max(0.0, min(inc, through_cycle) - m) * (1 - 1 / factor)


def _scenario(model, signal, case, *, corroborate=False):
    """Return five annual growth factors and a year-five operating margin."""
    path = model["horizons"]["5"]
    upper = case == "upper"
    maturity = path[case + "_terminal_growth"]
    sector = model["sector"]
    _, ceiling_rate, fade, _ = GROUPS[sector]
    cycle = sector == "memory"
    support = signal["strength"]
    trend = signal["annual"]
    trust = signal["credibility"]
    normalized = path[case + "_margin"]
    roic = path[case + "_incremental_roic"]
    cap = min(ceiling_rate, (0.30 if upper else 0.20))
    if cycle:
        cap = 0.08 if upper else 0.05
    # A mandate to reinvest is conditional on positive excess returns.
    funded = min(cap, roic * (0.50 if upper else 0.35))
    history = _clip(trend["cagr"], -0.10, cap)
    blend = 0.60 * trust
    level = blend * history + (1 - blend) * funded
    level = maturity + (level - maturity) * (0.5 + 0.5 * support)
    prior = path[case + "_steps"]
    first = prior[0]
    if not upper and not cycle and first > 0:
        first += 0.5 * support * (path["upper_steps"][0] - first)
        # Growth interpolation cannot borrow the high case's financing capacity.
        cash_ok = valid(model["ttm_fcf"]) and model["ttm_fcf"] > 0
        allowance = 0.10 + 0.05 * cash_ok + 0.05 * model["confirmed_demand"]
        first = min(first, roic + allowance)
    # A broad-based expansion persists longer than a single-quarter jump.
    # An established down-cycle can recover, but cannot skip the observed first year.
    persistence = (1 + fade) / 2 if upper else fade
    if first < level:
        persistence = fade
    elif not cycle:
        persistence += 0.5 * (1 - persistence) * support
    steps = [level + (first - level) * persistence**i for i in range(5)]
    if corroborate and not cycle:
        steps = [first + (level - first) * i / 4 for i in range(5)]
        persistence = None
    if upper:
        # Do not invert growth ordering when one case is already rebounding.
        steps = [max(g, b) for g, b in zip(steps, path["base_steps"])]
    factor = prod(1 + g for g in steps)
    operating_leverage = 0.0
    if factor > 1 and not cycle:
        m = model["reported_margin"]
        inc = signal["incremental_margin"]
        # Fixed costs shrink as a share of revenue only on actual expansion.
        # The realized spread tempers the fixed-cost prior, and can cancel it.
        fixed_share = (0.35 if upper else 0.20) * max(0, 1 - m)
        spread = fixed_share
        if inc is not None:
            spread = 0.5 * (spread + _clip(inc - m, -fixed_share, fixed_share))
        trend_gain = _clip(
            (trend["margin"] - trend["prior_margin"]) / (trend["observations"] - 1),
            -0.03,
            0.03,
        )
        room = spread * (1 - 1 / factor) * (0.5 + 0.5 * support) + trust * trend_gain
        operating_leverage = _clip(room, 0, 0.14 if upper else 0.08)
        if corroborate:
            operating_leverage = min(
                operating_leverage, _confirmed_credit(trend, inc, m, factor)
            )
    margin = min(1.0, normalized + operating_leverage)
    if upper:
        margin = max(margin, path["base_margin"])
    return (
        {
            "steps": steps,
            "growth": factor**0.2 - 1,
            "margin": margin,
            "incremental_roic": margin * (1 - TAX) * model["sales_to_capital"],
        },
        {
            "target": level,
            "funded": funded,
            "persistence": persistence,
            "old_margin": normalized,
            "margin": margin,
            "steps": steps,
            "incremental_margin_credit": margin - normalized,
        },
    )


def _retain(old, why):
    return {**old, "version": VERSION, "drivers": {"mode": why}, "actionable": False}


def study(data, price, guides, *, allow_live=False, corroborate=False):
    """Keep the prior forecast if evidence is insufficient. Never fill model gaps."""
    old = previous(data, price, guides, allow_live=allow_live)
    if old["status"] != "ok":
        return _retain(old, "unavailable")
    if old["quality"] != "full" and not (
        corroborate and len(data["qs"]) == 4 and "incomplete_yoy" not in old["flags"]
    ):
        return _retain(old, "incomplete_history")
    # Neither the price nor the prior inverse answer enters scenario construction.
    model = ceiling(data, None, allow_live=allow_live)
    path = model["horizons"]["5"]
    if path["base_incremental_roic"] <= model["discount"]:
        return _retain(old, "return_below_cost")
    annual = anchor(data["symbol"], data["day"], model["fiscal_end"])
    if annual is None:
        return _retain(old, "no_annual_anchor")
    if annual["end"] == model["fiscal_end"] and annual.get("sources"):
        # Annual amounts are USD, whereas quarterly inputs are USD millions.
        # Allow for reported precision, never merge conflicting fiscal totals.
        for key in ("operating", "revenue"):
            total = fsum(q[key] for q in data["qs"])
            annual_total = annual["sources"][-1][key] / 1e6
            if abs(total - annual_total) > max(2.0, abs(annual_total) * 0.005):
                return _retain(old, "annual_mismatch")
    if not (
        annual["filed"] < data["day"]
        and annual["end"] <= model["fiscal_end"]
        and annual["observations"] in (3, 4)
    ):
        raise ValueError("Unverified annual evidence")
    ev = _evidence(data["qs"], model, annual)
    if ev is None:
        return _retain(old, "no_comparable_margins")
    for case in ("base", "upper"):
        updates, ev[case] = _scenario(model, ev, case, corroborate=corroborate)
        path.update({case + "_" + k: v for k, v in updates.items()})
    cases = {k: project(model, k) for k in ("base", "upper", "stress")}
    if not 0 < cases["base"]["value"] <= cases["upper"]["value"]:
        return _retain(old, "unfunded_scenario")
    implied, status = required(model, price)
    gap = cases["base"]["growth"] - implied if implied is not None else None
    normalized = []
    for case in ("base", "upper"):
        income = (
            cases[case]["sales3"] * path[case + "_margin"]
            - max(0, model["net_debt"]) * INTEREST
        )
        normalized.append(
            (income - max(income, 0) * TAX)
            / (model["shares"] * (1 + model["dilution"]) ** 3)
        )
    return {
        **old,
        **cases,
        "version": VERSION,
        "actionable": False,
        "drivers": {"mode": "anchored", **ev},
        "active": gap is not None and old["quality"] == "full",
        "gap": gap,
        "implied_growth": implied,
        "implied_status": status,
        "eps3": [cases[k]["eps3"] for k in ("base", "upper")],
        "eps5": [cases[k]["eps5"] for k in ("base", "upper")],
        "normalized_eps3": normalized,
        "assumptions": {
            **old["assumptions"],
            "first_growth": path["base_steps"][0],
            "upper_first_growth": path["upper_steps"][0],
            "fade": ev["base"]["persistence"],
            "upper_fade": ev["upper"]["persistence"],
        },
    }


def challenger(data, price, guides, *, allow_live=False):
    """Exploratory only. A better operating history cannot repair a share denominator."""
    return {
        **study(data, price, guides, allow_live=allow_live, corroborate=True),
        "version": "2.8B",
        "exploratory": True,
    }
