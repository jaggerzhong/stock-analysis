"""First-touch research under monthly valuation rules.

One observation is the first month in each run of closes inside the band.
Each stock and month counts once per model and horizon. Horizons overlap.
These are event outcomes, not the returns of a funded trading strategy.
"""

from collections import defaultdict
from math import fsum, isfinite
from statistics import mean, median

from harness.historical_valuation import month, split_factor
from harness.risk_statistics import EPSILON, drawdown
from harness.sector_history import month_ends

MODELS = ("old", "value", "new")
HORIZONS = (3, 6, 12)


def _number(x):
    return type(x) in (float, int) and isfinite(x)


def _state(price, band):
    if band is None:
        return "missing"
    if not (
        isinstance(band, (list, tuple))
        and len(band) == 2
        and all(_number(x) for x in band)
        and 0 <= band[0] < band[1]
    ):
        raise ValueError("Expected ordered entry bounds or None")
    if price < band[0]:
        return "below"
    return "above" if price > band[1] else "inside"


def _open_check(row, band, raw):
    """Compare the actual open to the band expressed in signal-date shares."""
    s, entry = row["symbol"], row["entry"]
    bar = raw.get(s, {}).get(entry)
    if not bar or not _number(bar[0]) or bar[0] <= 0:
        raise ValueError(f"Missing or invalid raw open for {s} {entry}")
    offer = bar[0] * split_factor(s, row["asof"], entry)
    return {
        "raw_open": bar[0],
        "equivalent_open": offer,
        "filled": band[0] <= offer <= band[1],
    }


def _signals(rows, sessions, ends, raw):
    """Only raw closes select signals. Optional open checks label them afterward."""
    index = {d: i for i, d in enumerate(sessions)}
    pools = defaultdict(set)
    models = MODELS + tuple(
        k for k in ("wider", "probe") if any(k + "_entry" in r for r in rows)
    )
    summary = {
        m: dict.fromkeys(
            ("total", "missing", "below", "above", "inside", "repeated", "triggers"),
            0,
        )
        for m in models
    }
    if raw is not None:
        for counts in summary.values():
            counts["gapped"] = 0
    events = []
    last_inside, reserved_until = {}, {}
    for row in sorted(rows, key=lambda r: (r["asof"], r["symbol"])):
        d, s, price = row["asof"], row["symbol"], row["price"]
        t = month(d)
        if (
            not s
            or s in pools[d]
            or ends.get(t) != d
            or index[d] + 1 >= len(sessions)
            or sessions[index[d] + 1] != row["entry"]
            or month(row["entry"]) != t + 1
            or not _number(price)
            or price <= 0
        ):
            raise ValueError("Invalid or duplicate month-end observation")
        pools[d].add(s)
        for model in models:
            band = row[model + "_entry"]
            state = _state(price, band)
            counts = summary[model]
            counts["total"] += 1
            counts[state] += 1
            if state != "inside":
                continue
            repeated = last_inside.get((model, s)) == t - 1
            last_inside[model, s] = t
            if repeated:
                counts["repeated"] += 1
                continue
            counts["triggers"] += 1
            check = _open_check(row, band, raw) if raw is not None else {}
            if check and not check["filled"]:
                counts["gapped"] += 1
            for h in HORIZONS:
                # Reserve before observing prices or coverage. A missing outcome
                # must not promote a later event into this sensitivity sample.
                key = model, s, h
                keep = t >= reserved_until.get(key, t)
                if keep:
                    reserved_until[key] = t + h
                events.append(
                    {
                        "model": model,
                        "symbol": s,
                        "asof": d,
                        "entry": row["entry"],
                        "price": price,
                        "low": band[0],
                        "high": band[1],
                        "months": h,
                        "exit": ends.get(t + h),
                        "nonoverlap": keep,
                        **check,
                    }
                )
    return summary, pools, events


def _marks(tape, days, fee):
    """Enter at the next adjusted open without retesting the raw band."""
    if any(day not in tape for day in days):
        return None
    buy = tape[days[0]][0]
    closes = [tape[d][1] for d in days]
    if not all(_number(v) and v > 0 for v in (buy, *closes)):
        raise ValueError("Invalid adjusted opening price or daily mark")
    nav = [v / (buy * (1 + fee)) for v in closes]
    nav[-1] *= 1 - fee
    return nav


def _cohort(pool, tapes, days, fee):
    # Equal dollars at entry, buy and hold the entire initial pool. No later
    # listing, rebalance or drop of a company without a valuation.
    paths = {s: _marks(tapes.get(s, {}), days, fee) for s in sorted(pool)}
    if any(marks is None for marks in paths.values()):
        return None
    equal = [fsum(v) / len(pool) for v in zip(*paths.values())]
    benchmark = drawdown([{"day": d, "nav": v} for d, v in zip(days, equal)], "nav")
    return paths, equal[-1] - 1, benchmark["mdd"]


def _label(events, sessions, pools, tapes, fee):
    index = {d: i for i, d in enumerate(sessions)}
    cohorts = {}
    for event in events:
        first, last = event["entry"], event["exit"]
        event.update(
            status="pending",
            equal=None,
            equal_mdd=None,
            excess=None,
            mdd=None,
            trough=None,
            peak=None,
            min_return=None,
        )
        event["return"] = None
        if last is None:
            continue
        days = sessions[index[first] : index[last] + 1]
        key = first, last
        if key not in cohorts:
            cohorts[key] = _cohort(pools[event["asof"]], tapes, days, fee)
        if cohorts[key] is None:
            event["status"] = "incomplete"
            continue
        paths, equal, equal_mdd = cohorts[key]
        nav = paths[event["symbol"]]
        path = drawdown([{"day": d, "nav": v} for d, v in zip(days, nav)], "nav")
        event["return"] = nav[-1] - 1
        event.update(
            status="complete",
            equal=equal,
            equal_mdd=equal_mdd,
            excess=event["return"] - equal,
            min_return=min(0.0, min(nav) - 1),
            **{k: path[k] for k in ("mdd", "trough", "peak")},
        )


def _stats(events):
    done = [e for e in events if e["status"] == "complete"]
    returns = [e["return"] for e in done]
    return {
        "n": len(done),
        "pending": sum(e["status"] == "pending" for e in events),
        "incomplete": sum(e["status"] == "incomplete" for e in events),
        "mean": mean(returns) if done else None,
        "median": median(returns) if done else None,
        "positive_rate": mean(v > EPSILON for v in returns) if done else None,
        "equal": mean(e["equal"] for e in done) if done else None,
        "excess": mean(e["excess"] for e in done) if done else None,
        "win_rate": mean(e["excess"] > EPSILON for e in done) if done else None,
        "mean_mdd": mean(e["mdd"] for e in done) if done else None,
        "mean_equal_mdd": mean(e["equal_mdd"] for e in done) if done else None,
        "worst_mdd": min((e["mdd"] for e in done), default=None),
        "worst_return": min(returns, default=None),
        "worst_from_entry": min((e["min_return"] for e in done), default=None),
    }


def evaluate(rows, tapes, end, fee=0.0005, *, raw=None):
    """Evaluate first touches using complete adjusted sessions through end.

    With raw bars, also report the overlapping subset still inside at the
    next open. Gaps do not reset runs or alter the unconditional results.
    """
    rows = list(rows)
    if not rows or not _number(fee) or not 0 <= fee < 1:
        raise ValueError("Missing monthly pool or invalid one-way fee")
    first = min(r["asof"] for r in rows)
    sessions = sorted(d for d in tapes["SPY.US"] if first <= d <= end)
    ends = month_ends(sessions, first, end)
    summary, pools, events = _signals(rows, sessions, ends, raw)
    _label(events, sessions, pools, tapes, fee)
    for model, counts in summary.items():
        counts["horizons"] = {}
        for h in HORIZONS:
            group = [e for e in events if e["model"] == model and e["months"] == h]
            counts["horizons"][str(h)] = {
                **_stats(group),
                "nonoverlap": _stats([e for e in group if e["nonoverlap"]]),
            }
            if raw is not None:
                counts["horizons"][str(h)]["filled"] = _stats(
                    [e for e in group if e["filled"]]
                )
    return summary, events
