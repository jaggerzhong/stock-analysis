"""V2.7 cash flows and selection. Independent of execution and outcome labels."""

from math import fsum, isfinite, prod

from analysis.v25_delivery import valid
from analysis.v26_ceiling import INTEREST, TAX, ceiling
from analysis.v26_selection import execution_score

VERSION = "2.7"
EXCLUDED = {
    "DUK.US": "受监管公用事业需独立资本回收模型",
    "COIN.US": "托管资金与公司现金流尚未分离",
}


def project(model, case="base", *, scale=1.0):
    """Five operating years, five transition years, then constant growth.

    Varying scale changes only explicit sales factors for the inverse problem.
    The period-5 to terminal transition follows the revised growth rate.
    """
    path = model["horizons"]["5"]
    if case not in ("base", "upper", "stress") or not valid(scale) or scale <= 0:
        raise ValueError("Invalid projection")
    label = "upper" if case == "upper" else "base"
    if not all(valid(g) for g in path[label + "_steps"]) or not all(
        valid(model[k]) and model[k] > 0
        for k in ("sales_to_capital", "shares", "annual_sales")
    ):
        raise ValueError("Invalid sales, growth, capital or shares")
    margin = path[label + "_margin"]
    rate = model["discount"]
    steady = path[label + "_terminal_growth"]
    steps = [(1 + v) * scale - 1 for v in path[label + "_steps"]]
    if case == "stress":
        margin = min(model["reported_margin"], margin) * 0.9
        steps = [min(0.0, g) for g in steps]
        steady = 0.0
    if len(steps) != 5 or min(steps) <= -1 or not 0 <= steady < rate:
        raise ValueError("Invalid cash-flow path")
    growth = prod(1 + g for g in steps) ** 0.2 - 1
    fifth = steps[-1]
    steps.extend(fifth + (steady - fifth) * i / 5 for i in range(1, 6))
    turns = model["sales_to_capital"]
    disc = (1 + rate) * (1 + model["dilution"])
    sales = model["annual_sales"]
    cash = []
    earnings = {}
    for year, g in enumerate(steps, 1):
        last = sales
        sales = last * (1 + g)
        m = margin
        if year < 5 and case != "stress":
            m += (model["reported_margin"] - margin) * (1 - year / 5)
        if year in (3, 5):
            earnings[f"sales{year}"] = sales
            earnings[f"op{year}"] = sales * m
            income = sales * m - max(0, model["net_debt"]) * INTEREST
            shares = model["shares"] * (1 + model["dilution"]) ** year
            earnings[f"eps{year}"] = (income - max(0, income) * TAX) / shares
        cash.append(
            (sales * m * (1 - TAX) - max(0.0, sales - last) / turns) / disc**year
        )
    terminal = (
        sales
        * ((1 + steady) * margin * (1 - TAX) - steady / turns)
        / (rate - steady)
        / disc**10
    )
    value = (fsum(cash) + terminal - model["net_debt"]) / model["shares"]
    if not isfinite(value):
        raise ArithmeticError("Non-finite model")
    return {
        "value": value,
        "growth": growth,
        "terminal": terminal / model["shares"],
        "explicit": fsum(cash) / model["shares"],
        "year10_sales": sales,
        **earnings,
    }


def required(model, price):
    """Only invert on a rising branch. Return a reason for any unidentifiable rate."""
    if not valid(price) or price <= 0:
        return None, "missing_price"
    p = model["horizons"]["5"]
    if p["base_incremental_roic"] <= model["discount"]:
        return None, "low_incremental_return"
    anchor = 1 + p["base_growth"]
    low, high = 0.1 / anchor, 3 / anchor
    grid = [
        project(model, scale=low + (high - low) * i / 20)["value"] for i in range(21)
    ]
    if any(grid[i] <= grid[i - 1] for i in range(1, len(grid))):
        return None, "not_monotone"
    if not grid[0] <= price <= grid[-1]:
        return None, "outside_search_range"
    for _ in range(46):
        mid = (low + high) / 2
        if project(model, scale=mid)["value"] < price:
            low = mid
        else:
            high = mid
    return anchor * (high + low) / 2 - 1, "ok"


def unavailable(s, d, price, reason):
    return {
        "symbol": s,
        "day": d,
        "price": price,
        "status": reason,
        "active": False,
        "execution": False,
        "version": VERSION,
    }


def study(data, price, guides, *, allow_live=False):
    s, d = data["symbol"], data["day"]
    if s in EXCLUDED:
        return unavailable(s, d, price, EXCLUDED[s])
    model = ceiling(data, price, allow_live=allow_live)
    if model["status"] != "ok":
        return unavailable(s, d, price, model["status"])
    cases = {k: project(model, k) for k in ("base", "upper", "stress")}
    if not 0 < cases["base"]["value"] <= cases["upper"]["value"]:
        return unavailable(s, d, price, "inconsistent_scenarios")
    implied, status = required(model, price)
    gap = cases["base"]["growth"] - implied if implied is not None else None
    ev = execution_score(data, guides, allow_live=allow_live)
    return {
        "symbol": s,
        "day": d,
        "price": price,
        "status": "ok",
        "execution": False,
        "version": VERSION,
        "active": gap is not None and model["quality"] == "full",
        "quality": model["quality"],
        "fiscal_end": model["fiscal_end"],
        "debt": model["net_debt"],
        "shares": model["shares"],
        "reported_margin": model["reported_margin"],
        "flags": model["flags"],
        "discount": model["discount"],
        "assumptions": {
            k: model[k]
            for k in (
                "first_growth",
                "upper_first_growth",
                "fade",
                "dilution",
                "sales_to_capital",
            )
        },
        "implied_growth": implied,
        "implied_status": status,
        "gap": gap,
        "eps3": [cases[k]["eps3"] for k in ("base", "upper")],
        "normalized_eps3": [
            model["horizons"]["3"][k + "_eps"] for k in ("base", "upper")
        ],
        "eps5": [cases[k]["eps5"] for k in ("base", "upper")],
        **ev,
        **cases,
    }


def scores(rows, *, relative=False):
    """Earnings quality controls the positive side. Missing records stay neutral."""
    if (
        not rows
        or len({r["symbol"] for r in rows}) != len(rows)
        or len({r["day"] for r in rows}) != 1
    ):
        raise ValueError("One complete cross section is required")
    gaps = {r["symbol"]: r["gap"] for r in rows if r["active"]}
    delivery = {r["symbol"]: r["execution_score"] for r in rows if r["active"]}
    if not all(valid(x) for x in gaps.values()) or not all(
        valid(x) and abs(x) <= 1 for x in delivery.values()
    ):
        raise ValueError("Invalid cross section")

    def midrank(values, name):
        return (
            sum(g < values[name] for g in values.values())
            - sum(g > values[name] for g in values.values())
        ) / (len(values) - 1)

    out = {}
    for r in rows:
        s = r["symbol"]
        quality = gap = score = 0.0
        rank = None
        if s in gaps and len(gaps) >= 4:
            rank = midrank(gaps, s)
            quality = midrank(delivery, s) if relative else delivery[s]
            gap = rank
            score = 0.75 * quality + 0.25 * rank
            if delivery[s] <= 0:
                score = min(score, 0.0)
                quality = min(quality, 0.0)
        out[s] = {"combined": score, "quality": quality, "growth": gap, "rank": rank}
    return out


def transfer(scored, field="combined", blocked=(), *, tilt=0.30):
    """Self-financing tilts against equal weight. V2.7 uses a 30% limit."""
    if not valid(tilt) or not 0 <= tilt <= 1:
        raise ValueError("Invalid self-financing tilt")
    if not scored or not all(
        valid(x.get(field)) and abs(x[field]) <= 1 for x in scored.values()
    ):
        raise ValueError("Expected nonempty scores in [-1, 1]")
    base = 1 / len(scored)
    up = {s: max(0.0, x[field]) if s not in blocked else 0.0 for s, x in scored.items()}
    down = {s: max(0.0, -x[field]) for s, x in scored.items()}
    buys, sells = fsum(up.values()), fsum(down.values())
    budget = tilt * base * min(buys, sells)
    if not budget:
        return dict.fromkeys(scored, base)
    return {s: base + budget * (up[s] / buys - down[s] / sells) for s in scored}
