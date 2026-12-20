"""Post-hoc risk diagnostics. No strategy selection or broker integration."""

from collections import defaultdict
from datetime import date
from math import fsum, isclose, sqrt

from harness.ab_turnover import trade


def downside_target(target, equal, tapes, window):
    """Use only observable trailing close pairs. New issues start neutral."""
    if len(window) != 64 or target.keys() != equal.keys():
        raise ValueError("Expected 63 sessions of returns and aligned targets")
    downside = [0.0, 0.0]
    for i in range(1, len(window)):
        a, b = window[i - 1], window[i]
        returns = {
            s: tapes[s][b][1] / tapes[s][a][1] - 1
            for s in target
            if a in tapes[s] and b in tapes[s]
        }
        if not returns:
            raise ValueError("No trailing observations")
        for j, w in enumerate((target, equal)):
            visible = fsum(w[s] for s in returns)
            value = fsum(ret * w[s] for s, ret in returns.items()) / visible
            downside[j] += min(value, 0) ** 2
    return min(1.0, max(0.70, sqrt(downside[1] / downside[0]))) if downside[0] else 1.0


def scale(w, gross):
    return {s: gross * x for s, x in w.items()}


def diagnostics(regular, sessions, tapes, end, nav):
    """Size against downside and a fully invested shadow NAV. Labels are never used."""
    by_day = {p["asof"]: p for p in regular}
    gross = 1.0
    marks = [1.0]
    monthly, weekly = [], []
    for i, d in enumerate(sessions):
        if d < regular[0]["asof"] or d >= end:
            continue
        if d != regular[0]["asof"]:
            marks.append(nav[d]["full_risk"])
        if d in by_day:
            plan = by_day[d]
            target = plan["weights"]["full_risk"]
            equal = plan["weights"]["watchlist"]
            entry = sessions[i + 1]
            mix = {s: 0.7 * equal[s] + 0.3 * target[s] for s in target}
            w = {}
            for k, dist in (("budget", target), ("core", mix)):
                amount = downside_target(dist, equal, tapes, sessions[i - 63 : i + 1])
                w[k] = scale(dist, amount)
                w[k + "_equal"] = scale(equal, amount)
            monthly.append({**plan, "weights": w})
        elif (
            date.fromisoformat(d).isocalendar()[:2]
            == date.fromisoformat(sessions[i + 1]).isocalendar()[:2]
        ):
            continue
        level = marks[-1] / max(marks[-126:])
        new = 0.7 if level <= 0.92 else 1.0 if level >= 0.95 else gross
        if new == gross and d not in by_day:
            continue
        gross = new
        if d in by_day:
            dist = target
        else:
            drift = {
                s: x * tapes[s][d][1] / tapes[s][entry][0] for s, x in target.items()
            }
            dist = scale(drift, 1 / fsum(drift.values()))
        weekly.append(
            {
                **plan,
                "asof": d,
                "weights": {
                    "shadow": scale(dist, gross),
                    "shadow_equal": scale(equal, gross),
                },
            }
        )
    return monthly, weekly


def attribution(plans, model, fee, tapes, daily, peak, trough):
    """Reconcile overnight + intraday P&L and fees against a fixed peak NAV."""
    orders = {p["asof"]: p["weights"][model] for p in plans}
    cash = 1.0
    units = {}
    change = defaultdict(float)
    fees = 0.0
    previous = plans[0]["asof"]
    base = None
    for row in daily:
        d = row["day"]
        held = {s: n * tapes[s][d][0] for s, n in units.items()}
        if d > peak:
            for s, n in units.items():
                change[s] += held[s] - n * tapes[s][previous][1]
        if previous in orders:
            cash, value, _, cost = trade(cash, held, orders[previous], fee)
            if d > peak:
                fees += cost
            units = {s: v / tapes[s][d][0] for s, v in value.items()}
        close = {s: n * tapes[s][d][1] for s, n in units.items()}
        if d > peak:
            for s, n in units.items():
                change[s] += close[s] - n * tapes[s][d][0]
        if d == daily[-1]["day"]:
            fees += fee * fsum(close.values())
        if d == peak:
            base = row[model]
        if d == trough:
            if base is None:
                raise ValueError("Missing peak")
            pnl = {
                s: x / base for s, x in sorted(change.items(), key=lambda pair: pair[1])
            }
            pnl["fees"] = -fees / base
            if not isclose(fsum(pnl.values()), row[model] / base - 1, abs_tol=1e-10):
                raise ArithmeticError("Attribution does not reconcile")
            return pnl
        previous = d
    raise ValueError("Missing trough")
