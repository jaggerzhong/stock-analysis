"""Auditable monthly open-to-open backtest for cash and long-only equity portfolios."""

from collections import defaultdict
from math import isfinite
from statistics import mean

from analysis.ab_risk import RULES, allocate, factors
from harness.risk_statistics import drawdown
from harness.valuation_experiment import adjacent


def signals(months, records, tapes, drop=(), rules=RULES):
    """Drop companies before ranking, computing medians or sizing the equal core."""
    by_day = defaultdict(list)
    for r in records:
        if r["symbol"] not in drop and r["new"]:
            by_day[r["day"]].append(r)
    sessions = sorted(tapes["SPY.US"])
    plans = []
    for day in months[:-1]:
        rows = by_day[day]
        names = sorted(r["symbol"] for r in rows)
        info = factors(day, names, tapes, sessions, rules)
        weights = allocate(rows, info, rules)
        plans.append(
            {
                "asof": day,
                "pool": names,
                "bear": info["SPY.US"]["up"] is False,
                "weak": [s for s in names if info[s]["up"] is False],
                "missing_trend": [s for s in names if info[s]["up"] is None],
                "missing_vol": [s for s in names if info[s]["returns"] is None],
                "missing_momentum": [s for s in names if info[s]["momentum"] is None],
                "weights": weights,
            }
        )
    return plans


def align_exposure(plans, models):
    """Ex-post reference only. Never feed sample means into a signal."""
    available = [p for p in plans if p["weights"]["equal"]]
    scale = {
        m: mean(sum(p["weights"][m].values()) for p in available) if available else 0
        for m in models
    }
    return [
        {
            **p,
            "weights": {
                **p["weights"],
                **{
                    "fixed_" + m: {k: v * w for k, v in p["weights"]["equal"].items()}
                    for m, w in scale.items()
                },
            },
        }
        for p in plans
    ]


def replay(plans, end, tapes, fee=RULES["fee"], delay=1, detail=True):
    """Rebalance at the delayed open. Allocate costs only to the traded sleeve.

    Mark daily to close, charge sales and purchases separately even for unchanged
    names, liquidate the final positions once. Cash does not earn or cost anything.
    """
    if not plans or type(delay) is not int or delay < 1 or not 0 <= fee < 1:
        raise ValueError("Invalid horizon, delay or fee")
    models = list(plans[0]["weights"])
    calendar = sorted(tapes["SPY.US"])
    idx = {day: i for i, day in enumerate(calendar)}
    boundaries = [idx[p["asof"]] + delay for p in plans] + [idx[end] + 1]
    if any(a >= b for a, b in adjacent(boundaries)):
        raise ValueError("No valid execution interval")
    monthly = []
    daily = []
    ledger = []
    capital = dict.fromkeys(models, 1.0)
    # Overnight returns and exit costs belong to the next trading day's ledger.
    carry = {k: {} for k in models}
    for p, (i, j) in zip(plans, adjacent(boundaries)):
        if p["weights"].keys() != capital.keys():
            raise ValueError("Portfolio set changed")
        days = calendar[i:j]
        last = j == idx[end] + 1
        month = {k: v for k, v in p.items() if k != "weights"}
        month["entry"] = days[0]
        month["exit"] = end if last else calendar[j]
        block = [{"day": d} for d in days]
        for key, w in p["weights"].items():
            exposure = sum(w.values())
            if (
                not set(w) <= set(p["pool"])
                or exposure > 1 + 1e-12
                or any(not isfinite(z) or z < 0 for z in w.values())
            ):
                raise ValueError("Invalid or ineligible position")
            start = capital[key]
            cash = start * max(0, 1 - exposure)
            month[key] = w
            units = {
                s: start * z / (1 + fee) / tapes[s][days[0]][0] for s, z in w.items()
            }
            previous = {s: tapes[s][days[0]][0] for s in units}
            first = carry[key]
            first["fees"] = first.get("fees", 0) - start * exposure * fee / (1 + fee)
            for a, d in enumerate(days):
                value = sum(q * tapes[s][d][1] for s, q in units.items())
                block[a][key] = cash + value
                if detail:
                    pnl = first if a == 0 else {}
                    for s, q in units.items():
                        close = tapes[s][d][1]
                        pnl[s] = pnl.get(s, 0) + q * (close - previous[s])
                        previous[s] = close
                    ledger.append({"day": d, "model": key, "pnl": pnl})
            if last:
                if detail:
                    pnl["fees"] = pnl.get("fees", 0) - value * fee
                capital[key] = cash + value * (1 - fee)
                block[-1][key] = capital[key]
            else:
                opening = {s: tapes[s][calendar[j]][0] for s in units}
                sold = sum(q * opening[s] for s, q in units.items())
                capital[key] = cash + sold * (1 - fee)
                if detail:
                    carry[key] = {
                        s: q * (opening[s] - previous[s]) for s, q in units.items()
                    }
                    carry[key]["fees"] = -sold * fee
            month[key + "_return"] = capital[key] / start - 1
        daily.extend(block)
        monthly.append(month)
    stats = {}
    for key in models:
        gross = [sum(m[key].values()) for m in monthly]
        stats[key] = {
            "model": key,
            "start": daily[0]["day"],
            "end": daily[-1]["day"],
            "months": len(plans),
            "active": sum(x > 0 for x in gross),
            "exposure": mean(gross),
            "max_weight": max(max(m[key].values(), default=0) for m in monthly),
            "total": capital[key] - 1,
            "cagr": capital[key] ** (12 / len(plans)) - 1,
            **drawdown(daily, key),
        }
    return stats, monthly, daily, ledger
