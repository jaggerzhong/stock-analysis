"""Outcome-only V2.8 valuation diagnostics. Never imported by portfolio signals.

Each formation month gets one vote, including for cumulative return spreads.
The 12/24/36-month labels overlap. These are not annualized strategy returns.
"""

from math import fsum, sqrt
from statistics import mean

from analysis.forward_earnings import positive
from harness.historical_valuation import month
from harness.sector_history import month_ends
from harness.valuation_experiment import adjacent

HORIZONS = (12, 24, 36)
FEE = 0.0005


def _ranks(values):
    """Twice the centered midrank. Ties have equal weight and never split."""
    return {
        k: sum((v > other) - (v < other) for other in values.values())
        for k, v in values.items()
    }


def _groups(values):
    if len(values) < 4:
        return {}
    cut = len(values) / 3
    return {
        s: "cheap" if r >= cut else "expensive" if r <= -cut else "middle"
        for s, r in _ranks(values).items()
    }


def _signals(plan):
    """Use only the raw close and matching per-share DCF from this vintage."""
    day, pool, rows = plan["asof"], plan["pool"], plan["rows"]
    if (
        not pool
        or len(set(pool)) != len(pool)
        or list(pool) != [r["symbol"] for r in rows]
    ):
        raise ValueError("Expected one valuation row per issuer in pool order")
    panel = []
    for r in rows:
        if r["day"] != day or r["version"] != "2.8":
            raise ValueError("Unexpected valuation date or model")
        price = r["price"]
        ok = r["status"] == "ok"
        value = r["base"]["value"] if ok else None
        if (
            not positive(price)
            or (ok and not positive(value))
            or (r["active"] and not ok)
        ):
            raise ValueError("Invalid valuation or close")
        panel.append(
            {
                "asof": day,
                "symbol": r["symbol"],
                "price": price,
                "value": value,
                "upside": value / price - 1 if ok else None,
                "status": r["status"],
                "mode": r["drivers"]["mode"],
                "active": r["active"],
            }
        )
    for name in ("all", "active"):
        groups = _groups(
            {
                r["symbol"]: r["upside"]
                for r in panel
                if r["upside"] is not None and (name == "all" or r["active"])
            }
        )
        for r in panel:
            r[name + "_group"] = groups.get(r["symbol"])
    return panel


def _label(tape, entry, exit_day):
    # Adjusted bars only. Buying and selling the whole stake matches trade().
    if entry not in tape or exit_day not in tape:
        return None
    buy, sell = tape[entry][0], tape[exit_day][1]
    if not positive(buy) or not positive(sell):
        raise ValueError("Invalid adjusted holding price")
    return sell / buy * (1 - FEE) / (1 + FEE) - 1


def _stats(panels, group):
    correlations, baskets = [], []
    for panel in panels:
        subset = [r for r in panel if r[group]]
        if not subset:
            continue
        x = _ranks({r["symbol"]: r["upside"] for r in subset})
        y = _ranks({r["symbol"]: r["return"] for r in subset})
        scale = sqrt(fsum(v * v for v in x.values()) * fsum(v * v for v in y.values()))
        if scale:
            correlations.append(fsum(x[k] * y[k] for k in x) / scale)
        cheap = [r["return"] for r in subset if r[group] == "cheap"]
        expensive = [r["return"] for r in subset if r[group] == "expensive"]
        if cheap and expensive:
            baskets.append((mean(cheap), mean(expensive), panel[0]["equal"]))
    return {
        "eligible_months": len(baskets),
        "ic_months": len(correlations),
        "rank_ic": mean(correlations) if correlations else None,
        "positive_ic_share": mean(x > 0 for x in correlations)
        if correlations
        else None,
        "cheap": mean(a for a, _, _ in baskets) if baskets else None,
        "expensive": mean(b for _, b, _ in baskets) if baskets else None,
        "equal": mean(c for _, _, c in baskets) if baskets else None,
        "spread": mean(a - b for a, b, _ in baskets) if baskets else None,
        "cheap_excess": mean(a - c for a, _, c in baskets) if baskets else None,
    }


def evaluate(plans, tapes, end):
    """Rank before looking at outcomes. The control holds every original issuer.

    A missing constituent endpoint invalidates the whole matched month. Counts
    of coverage are measured at formation for all matured months, even those
    with incomplete labels. Pending horizons never receive a partial return.
    """
    plans = list(plans)
    if not plans:
        raise ValueError("No formation months")
    calendar = tapes["SPY.US"]
    starts = [p["asof"] for p in plans]
    ends = month_ends(calendar, starts[0], end)
    if starts != sorted(set(starts)) or not set(starts) <= set(ends.values()):
        raise ValueError("Expected distinct ordered month-end dates")
    sessions = sorted(day for day in calendar if starts[0] <= day <= end)
    following = dict(adjacent(sessions))
    signals = [_signals(p) for p in plans]
    summary, details = {}, []
    for horizon in HORIZONS:
        complete, matured = [], []
        pending = 0
        for day, panel in zip(starts, signals):
            entry = following.get(day)
            target = ends.get(month(day) + horizon)
            rows = [
                {
                    **r,
                    "months": horizon,
                    "entry": entry,
                    "exit": target,
                    "return": _label(tapes[r["symbol"]], entry, target)
                    if target
                    else None,
                }
                for r in panel
            ]
            equal = None
            if target is None:
                pending += 1
            else:
                matured.extend(rows)
                if all(r["return"] is not None for r in rows):
                    equal = mean(r["return"] for r in rows)
                    complete.append(rows)
            for r in rows:
                r["equal"] = equal
                r["outcome"] = (
                    "pending"
                    if not target
                    else "incomplete"
                    if equal is None
                    else "complete"
                )
            details.extend(rows)
        summary[str(horizon)] = {
            "months": len(plans) - pending,
            "pending": pending,
            "incomplete": len(plans) - pending - len(complete),
            "pool_n": len(matured),
            "valued_n": sum(r["upside"] is not None for r in matured),
            "active_n": sum(r["active"] for r in matured),
            "anchored_n": sum(r["mode"] == "anchored" for r in matured),
            "all": _stats(complete, "all_group"),
            "active": _stats(complete, "active_group"),
        }
    return summary, details
