"""Independent, symmetric execution score and priced-growth comparison."""

from math import exp, fsum
from statistics import mean

from analysis.v25_delivery import clip, delivery, valid
from analysis.v26_ceiling import ceiling


def execution_score(data, guides, *, allow_live=False):
    s, d = data["symbol"], data["day"]
    g = delivery(guides, s, d)
    margins = []
    cash = []
    for q in data["qs"][:4]:
        if not (allow_live and data["context"].get("verified_live") is True) and (
            not q.get("filed") or q["filed"] >= d
        ):
            raise ValueError("Unknown or future filing")
        if (
            all(
                valid(q.get(k))
                for k in ("revenue", "prior_revenue", "operating", "prior_operating")
            )
            and min(q["revenue"], q["prior_revenue"]) > 0
        ):
            delta = (
                q["operating"] / q["revenue"]
                - q["prior_operating"] / q["prior_revenue"]
            )
            margins.append(int(delta > 0.01 + 1e-12) - int(delta < -0.01 - 1e-12))
        if valid(q.get("fcf")):
            cash.append(int(q["fcf"] > 0))
    # Missing terms have no effect. Do not redistribute their weight.
    margin = mean(margins) if margins else None
    conversion = 2 * mean(cash) - 1 if cash else None
    signal = (
        0.50 * clip((g["gap"] or 0) / 0.05)
        + 0.30 * (margin or 0)
        + 0.20 * (conversion or 0)
    )
    return {
        "guide_count": g["n"],
        "guide_gap": g["gap"],
        "guide_hit": g["hit"],
        "margin_score": margin,
        "positive_cash": sum(cash),
        "cash_periods": len(cash),
        "execution_score": signal,
    }


def identify(valuation, price, evidence):
    out = {
        **evidence,
        "gap3": None,
        "gap5": None,
        "expensive": None,
        "gap_score": None,
        "signal": 0.0,
        "delivery_signal": 0.0,
        "growth_signal": 0.0,
    }
    if valuation["status"] != "ok" or not valid(price) or price <= 0:
        return {
            **out,
            "state": valuation["status"]
            if valuation["status"] != "ok"
            else "missing_price",
        }
    paths = [valuation["horizons"][n] for n in ("3", "5")]
    above = all(price > x["upper_value"] for x in paths)
    out["expensive"] = above
    for k, x in zip(("gap3", "gap5"), paths):
        if valid(x["implied_growth"]):
            out[k] = x["base_growth"] - x["implied_growth"]
    eligible = valuation["quality"] == "full"
    f = evidence["execution_score"]
    out["delivery_signal"] = f if eligible else min(0.0, f)
    if out["gap3"] is None or out["gap5"] is None:
        # Do not assign a fabricated growth hurdle. Direct DCF overrun remains visible.
        return {
            **out,
            "state": "unresolved_inverse" if not above else "above_both",
            "signal": -0.25 if above else 0.0,
            "growth_signal": -0.25 if above else 0.0,
        }
    g = mean(clip(out[k] / 0.15) for k in ("gap3", "gap5"))
    score = 0.45 * f + 0.55 * g
    if above:
        score = min(score, -0.25)
    if not eligible:
        score = min(score, 0.0)
    out.update(gap_score=g, signal=score, growth_signal=g if eligible else min(g, 0.0))
    if above:
        state = "above_both"
    elif not eligible:
        state = "partial"
    elif min(out["gap3"], out["gap5"]) > 0 and f > 0:
        state = "positive_both"
    elif g > 0 and f <= 0:
        state = "weak_delivery"
    elif g <= 0 and f > 0:
        state = "priced_in"
    else:
        state = "mixed"
    return {**out, "state": state}


def assess(data, price, guides, *, allow_live=False):
    v = ceiling(data, price, allow_live=allow_live)
    evidence = (
        execution_score(data, guides, allow_live=allow_live)
        if v["status"] == "ok"
        else {
            "guide_count": None,
            "guide_gap": None,
            "guide_hit": None,
            "margin_score": None,
            "positive_cash": None,
            "cash_periods": None,
            "execution_score": None,
        }
    )
    return {
        "symbol": data["symbol"],
        "asof": data["day"],
        "price": price,
        "model": v,
        **identify(v, price, evidence),
    }


def target(rows, key="signal"):
    """Leave absent/zero scores at exactly equal weight before the risk overlay."""
    symbols = {r["symbol"] for r in rows}
    if (
        not rows
        or len(symbols) != len(rows)
        or any(not valid(r[key]) or abs(r[key]) > 1 + 1e-12 for r in rows)
    ):
        raise ValueError("Invalid research pool or score")
    equal = 1.0 / len(rows)
    # Restrict overweights to positive scores, even in an expensive market.
    pos = {r["symbol"]: exp(0.70 * r[key]) - 1 for r in rows if r[key] > 0}
    neg = {r["symbol"]: 1 - exp(0.70 * r[key]) for r in rows if r[key] < 0}
    premium, discount = fsum(pos.values()), fsum(neg.values())
    budget = min(premium, discount)
    weights = {s: equal for s in sorted(symbols)}
    if budget > 0:
        for s, v in pos.items():
            weights[s] += equal * budget * v / premium
        for s, v in neg.items():
            weights[s] -= equal * budget * v / discount
    return weights
