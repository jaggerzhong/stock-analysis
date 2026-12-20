"""Monthly targets and confirmed market cash releases for two funded books.

All dollar amounts below use the month's post-trade NAV as one unit. The
valuation reserve stays in cash. Matching the initial cash and each release
does not imply equal cash percentages after the two portfolios drift.
"""

from math import fsum

from analysis.v25_delivery import valid
from analysis.v29_recovery import release

MODELS = ("candidate", "risk_matched")


def _initial(plan):
    base = plan["weights"]["v211"]
    candidate = plan["weights"]["candidate"]
    if (
        not base
        or len(base) != len(plan["pool"])
        or set(base) != set(plan["pool"])
        or set(base) != set(candidate)
        or any(
            not valid(w)
            or not valid(candidate[s])
            or not 0 < w <= 1
            or not 0.8 * w - 1e-12 <= candidate[s] <= w
            or candidate[s] <= 0
            for s, w in base.items()
        )
    ):
        raise ValueError("Inconsistent V2.11 and satellite weights")
    gross, invested = fsum(base.values()), fsum(candidate.values())
    if min(abs(gross - 0.9), abs(gross - 1)) > 1e-12:
        raise ValueError("Unexpected V2.11 market reserve")
    ratio = invested / gross
    initial = {
        "candidate": dict(candidate),
        "risk_matched": {s: w * ratio for s, w in base.items()},
    }
    return initial, gross, invested, ratio


def _open(tapes, symbol, day):
    value = tapes[symbol][day][0]
    if not valid(value) or value <= 0:
        raise ValueError("Invalid execution open")
    return value


def orders(plans, tapes, fee):
    """Create next-open weights for ab_turnover.simulate with MODELS."""
    if not valid(fee) or not 0 <= fee < 1:
        raise ValueError("Invalid one-way fee")
    days = sorted(tapes["SPY.US"])
    following = {prev: days[i] for i, prev in enumerate(days[:-1], 1)}
    result = []
    last = ""
    for p in plans:
        first = p["entry"]
        if (
            following.get(p["asof"]) != first
            or p["asof"][:7] >= first[:7]
            or last[:7] >= first[:7]
        ):
            raise ValueError("Unexpected monthly rebalance date")
        initial, gross, invested, ratio = _initial(p)
        core = {"pool": p["pool"], "qualified": []}
        result.append({**core, "asof": p["asof"], "weights": initial})
        last = first
        scale = dict.fromkeys(MODELS, 1.0)
        spend = 0.05 * ratio
        for stage, event in enumerate(p["paths"].get("confirmed", []), 1):
            entry = event["entry"]
            if (
                abs(gross - 0.9) > 1e-12
                or stage > 2
                or type(event["stage"]) is not int
                or event["stage"] != stage
                or following.get(event["asof"]) != entry
                or entry[:7] != first[:7]
                or entry <= last
            ):
                raise ValueError("Invalid market reserve release")
            last = entry
            relatives = {
                s: _open(tapes, s, entry) / _open(tapes, s, first) for s in p["pool"]
            }
            cash = max(0.0, 1 - invested - stage * spend)
            targets = {}
            for name, weights in initial.items():
                if ratio == 1:
                    targets[name] = release(weights, relatives, stage, fee)
                    continue
                marks = {s: w * relatives[s] for s, w in weights.items()}
                # Keep the original share mix. Each purchase increases the
                # common share multiplier, with fees included in spend.
                value = fsum(marks.values())
                scale[name] += spend / (1 + fee) / value
                nav = value * scale[name] + cash
                targets[name] = {s: v * scale[name] / nav for s, v in marks.items()}
            result.append({**core, "asof": event["asof"], "weights": targets})
    if not result:
        raise ValueError("No monthly targets")
    return result
