"""Long-only research allocations. No price after the decision close is consumed."""

import json
from bisect import bisect_right
from math import isfinite, sqrt
from pathlib import Path
from statistics import mean, median, stdev

from analysis.growth_regime import choose
from analysis.leading_signals import select

RULES = json.loads(
    (
        Path(__file__).resolve().parents[1] / "references/ab-risk-policy.json"
    ).read_bytes()
)
LABELS = {
    "equal": "同池等权",
    "growth": "旧季度模型",
    "reserve": "原 A+B",
    "blend": "等权核心加 A+B",
    "valuation": "估值约束",
    "momentum": "相对强度确认",
    "market": "大盘走弱时减半",
    "stock": "弱势个股留现金",
    "both": "大盘与个股同弱时留现金",
    "rotate": "弱势转强势，单股封顶",
    "volatility": "组合波动率控制",
    "supported": "仅加权有经营证据的候选",
    "confirmed": "季度成长和领先证据同时确认",
    "pullback": "经营证据支持且股价回落",
    "cashflow": "经营证据和正自由现金流",
    "balanced": "逆波动底仓加 A+B",
    "guarded": "经营证据加权并控制个股波动",
    "priced": "经营证据加估值门槛",
    "scaled": "按估值与股价比调节加权",
    "walk": "按过去三年结果逐年复选",
}


def factors(day, symbols, tapes, calendar, rules=RULES):
    """Use the actual month ends of the market, never the last nonmissing stock quote."""
    i = bisect_right(calendar, day)
    if not i or calendar[i - 1] != day:
        raise ValueError("Missing decision day")
    days = calendar[max(0, i - rules["vol_days"] - 1) : i]
    ends = []
    for d in reversed(calendar[:i]):
        if not ends or d[:7] != ends[-1][:7]:
            ends.append(d)
        if len(ends) > rules["momentum_months"] and len(ends) >= rules["trend_months"]:
            break
    data = {}
    for sym in sorted({*symbols, "SPY.US"}):
        prices = tapes[sym]
        trail = ends[: rules["trend_months"]]
        up = mom = None
        if len(trail) == rules["trend_months"] and all(t in prices for t in trail):
            up = prices[day][1] >= mean(prices[t][1] for t in trail)
        if (
            len(ends) > rules["momentum_months"]
            and ends[1] in prices
            and ends[rules["momentum_months"]] in prices
        ):
            mom = prices[ends[1]][1] / prices[ends[rules["momentum_months"]]][1] - 1
        returns = None
        if len(days) == rules["vol_days"] + 1 and all(t in prices for t in days):
            returns = [
                prices[days[j]][1] / prices[days[j - 1]][1] - 1
                for j in range(1, len(days))
            ]
        data[sym] = {"up": up, "momentum": mom, "returns": returns}
    return data


def _capped(weights, cap):
    """Redistribute within the surviving set, keep infeasible remainder in cash."""
    remaining = {s: w for s, w in weights.items() if w > 0}
    fixed = {}
    while remaining:
        scale = (1 - sum(fixed.values())) / sum(remaining.values())
        at_cap = [s for s, w in remaining.items() if w * scale > cap]
        if not at_cap:
            fixed.update({s: w * scale for s, w in remaining.items()})
            break
        for s in at_cap:
            fixed[s] = cap
            del remaining[s]
    return fixed


def _tilt(equal, picks, fraction):
    return (
        {
            s: w * (1 - fraction) + fraction * int(s in picks) / len(picks)
            for s, w in equal.items()
        }
        if picks
        else dict(equal)
    )


def _controls(weights, info, rules):
    bear = info["SPY.US"]["up"] is False
    weak = {s for s in weights if info[s]["up"] is False}
    strong = {s: w for s, w in weights.items() if s not in weak}
    paths = [info[s]["returns"] for s in weights]
    scale = 1.0
    if all(t is not None for t in paths):
        daily = [sum(w * r for w, r in zip(weights.values(), rs)) for rs in zip(*paths)]
        risk = stdev(daily) * sqrt(252)
        if risk > rules["vol_target"]:
            scale = rules["vol_target"] / risk
    return {
        "market": {s: w * rules["bear_exposure"] for s, w in weights.items()}
        if bear
        else weights,
        "stock": strong,
        "both": strong if bear else weights,
        "rotate": _capped(strong, rules["max_weight"]),
        "volatility": {s: w * scale for s, w in weights.items()},
    }


def _explore(rows, info, equal, ab, rules):
    """Second-stage hypotheses. These are not an independent holdout test."""
    share = rules["active_share"]
    cap = rules["max_weight"]
    selected = {r["symbol"]: r for r in rows if r["symbol"] in ab}
    growth = {s for s, r in selected.items() if r["growth"]["eligible"]}
    leading = {s for s, r in selected.items() if r["leading"]["families"]}
    supported = growth | leading

    def target(picks):
        return _capped(_tilt(equal, picks, len(picks) * share / 2), cap)

    # Capping one name recycles the excess into the other stocks.
    weights = target(supported)
    values = {
        s: selected[s]["new"] / selected[s]["price"] for s in ab if s in supported
    }
    bonus = {s: share / 2 * min(1, ratio) for s, ratio in values.items()}
    scaled = {
        s: w * (1 - sum(bonus.values())) + bonus.get(s, 0) for s, w in equal.items()
    }
    all_vol = {
        s: stdev(info[s]["returns"]) for s in equal if info[s]["returns"] is not None
    }
    if len(all_vol) == len(equal) and min(all_vol.values()) > 0:
        inverse = _capped({s: 1 / v for s, v in all_vol.items()}, cap)
        level = median(all_vol.values())
        guarded = _capped(
            {s: w * min(1, level / all_vol[s]) for s, w in weights.items()}, cap
        )
        neutral = _capped(
            {s: w * min(1, level / all_vol[s]) for s, w in equal.items()}, cap
        )
    else:
        inverse = equal
        guarded = weights
        neutral = equal
    return {
        "supported": weights,
        "confirmed": target(growth & leading),
        "pullback": target({s for s in supported if info[s]["up"] is False}),
        "cashflow": target(
            {s for s in supported if selected[s]["growth"]["cash_positive"]}
        ),
        "balanced": _capped(_tilt(inverse, ab, share), cap),
        "guarded": guarded,
        "priced": target(
            {s for s, v in values.items() if v >= rules["valuation_floor"]}
        ),
        "scaled": _capped(scaled, cap),
        "equal_balanced": inverse,
        "equal_guarded": neutral,
    }


def allocate(rows, info, rules=RULES):
    """Candidate filtering, including exclusions, must precede ranking and normalization."""
    methods = [
        "equal",
        "growth",
        "reserve",
        *rules["tests"],
        *rules["exploratory"],
        *rules["combined"],
        "equal_balanced",
        "equal_guarded",
        *["equal_" + k for k in rules["matched"]],
    ]
    if len(rows) < rules["min_names"]:
        return {k: {} for k in methods}
    symbols = sorted(r["symbol"] for r in rows)
    if len(set(symbols)) != len(rows) or any(
        not r["new"] or r["price"] <= 0 for r in rows
    ):
        raise ValueError("Expected distinct priced candidates")
    equal = dict.fromkeys(symbols, 1 / len(symbols))
    ab = select(rows, "reserve")
    share = rules["active_share"]
    blend = _tilt(equal, ab, share)
    ratios = {r["symbol"]: r["new"] / r["price"] for r in rows}
    strengths = [
        info[s]["momentum"] for s in symbols if info[s]["momentum"] is not None
    ]
    mid = median(strengths) if len(strengths) == len(rows) else None
    # Each of the two original picks earns its half of the tilt independently.
    # An unconfirmed share goes back to the entire equal basket.
    value = [s for s in ab if ratios[s] >= rules["valuation_floor"]]
    leaders = [s for s in ab if mid is not None and info[s]["momentum"] >= mid]
    out = {
        "equal": equal,
        "growth": dict.fromkeys(choose(rows, growth=True), 0.5),
        "reserve": dict.fromkeys(ab, 0.5),
        "blend": blend,
        "valuation": _tilt(equal, value, len(value) * share / 2),
        "momentum": _tilt(equal, leaders, len(leaders) * share / 2),
        **_controls(blend, info, rules),
        **_explore(rows, info, equal, ab, rules),
        **{"equal_" + k: v for k, v in _controls(equal, info, rules).items()},
    }
    if set(out) != set(methods):
        raise ValueError("Unknown portfolio test")
    for weights in out.values():
        if (
            any(not isfinite(w) or w < 0 for w in weights.values())
            or sum(weights.values()) > 1 + 1e-12
        ):
            raise ValueError("Invalid long-only weights")
    return out
