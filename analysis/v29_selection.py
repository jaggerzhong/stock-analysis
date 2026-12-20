"""Point-in-time stock ranking and constrained within-equity transfers for V2.9."""

from bisect import bisect_right
from math import fsum, isclose, isfinite

import numpy as np

from analysis.v25_delivery import valid
from analysis.v26_risk import (
    NAME_CAP,
    RISK_CAP,
    _contributions,
    _estimate,
    _history,
)
from analysis.v27_model import transfer
from analysis.v27_risk import TRACKING_ERROR, constrain
from analysis.v28_risk import _rank
from analysis.v28_risk import budget as previous


def _momentum(tape, sessions, horizon):
    # Omit the latest 21 sessions. Never impute a pre-listing price or bridge a gap.
    if len(sessions) <= horizon:
        return None
    window = sessions[-1 - horizon : -21]
    if any(d not in tape for d in window):
        return None
    start, stop = (tape[d][1] for d in (window[0], window[-1]))
    if not all(isfinite(x) and x > 0 for x in (start, stop)):
        raise ValueError("Invalid momentum price")
    return float(stop / start - 1)


def scores(rows, tapes, sessions, asof, mature, *, include_value=True):
    """All signals are dimensionless centered midranks, computed as of the close."""
    items = {r["symbol"]: r for r in rows}
    days = sessions[: bisect_right(sessions, asof)]
    if (
        not days
        or days[-1] != asof
        or days != sorted(set(days))
        or len(items) != len(rows)
        or any(r["day"] != asof for r in rows)
    ):
        raise ValueError("Expected aligned, unique observations")
    eligible = sorted(s for s in mature if items[s]["active"])
    result = {s: {"combined": 0.0} for s in sorted(items)}
    if len(eligible) < 4:
        return result
    fields = {k: {} for k in ("growth", "delivery", "value", "mom126", "mom252")}
    for s in eligible:
        r = items[s]
        if (
            not all(
                valid(v) and v > 0
                for v in (r["base"]["value"], r["price"], r["upper"]["value"])
            )
            or not valid(r["base"]["growth"])
            or not valid(r["execution_score"])
            or abs(r["execution_score"]) > 1
            or r["base"]["value"] > r["upper"]["value"]
        ):
            raise ValueError("Invalid operating or valuation evidence")
        fields["growth"][s] = r["base"]["growth"]
        fields["delivery"][s] = r["execution_score"]
        fields["value"][s] = r["base"]["value"] / r["price"] - 1
        for horizon in (126, 252):
            move = _momentum(tapes[s], days, horizon)
            if move is not None:
                fields[f"mom{horizon}"][s] = move
    for s in eligible:
        r = items[s]
        ranks = {
            k: _rank(values, s) if len(values) >= 4 and s in values else 0.0
            for k, values in fields.items()
        }
        raw = (
            0.35 * ranks["growth"]
            + 0.25 * ranks["delivery"]
            + 0.15 * (ranks["mom126"] + ranks["mom252"])
            + (0.10 * ranks["value"] if include_value else 0.0)
        )
        expensive = r["price"] > r["upper"]["value"]
        if r["execution_score"] <= 0:
            raw = min(raw, 0.0)
        elif raw > 0 and expensive:
            raw *= 0.5
        result[s] = {
            "combined": raw,
            "above_upper": expensive,
            "ranks": ranks,
            "inputs": {k: v.get(s) for k, v in fields.items()},
        }
    return result


def _repair(names, cov, signals, desired, base, risk):
    """Try only residual buys funded by residual sells, strongest spread first.

    A binding inherited variance or group constraint can otherwise zero every
    active weight. Never relax that constraint or move past the intended tilt.
    """
    if risk["scale"] >= 1 - 1e-12:
        return base, 0
    index = {s: i for i, s in enumerate(names)}
    w = np.array([base[s] for s in names])
    goal = np.array([desired[s] for s in names])
    limits = np.array([max(RISK_CAP, risk["equal_variance_share"][s]) for s in names])
    groups = [
        ([index[s] for s in g["symbols"]], max(g["cap"], g["equal"]))
        for g in risk["groups"]
    ]
    pairs = sorted(
        (signals[a]["combined"] - signals[b]["combined"], a, b)
        for a in names
        if desired[a] < base[a]
        for b in names
        if desired[b] > base[b]
    )
    changed = 0
    for _, a, b in pairs:
        i, j = index[a], index[b]
        amount = min(w[i] - goal[i], goal[j] - w[j], NAME_CAP - w[j])
        for step in range(8):
            delta = amount / (2**step)
            if delta < 1e-9:
                break
            z = w.copy()
            z[i] -= delta
            z[j] += delta
            v = z - 1 / len(names)
            if v @ cov @ v > TRACKING_ERROR**2 + 1e-14:
                continue
            if any(z[g].sum() > cap + 1e-13 for g, cap in groups):
                continue
            if np.any(_contributions(z, cov) > limits + 1e-11):
                continue
            w = z
            changed += 1
            break
    return dict(zip(names, w.tolist())), changed


def budget(rows, tapes, sessions, asof, *, include_value=True):
    """Return both the verified V2.8 control and the V2.9 initial monthly basket."""
    old, prior = previous(rows, tapes, sessions, asof)
    names = sorted(old)
    n = len(names)
    cov, corr, mature, _ = _estimate(_history(names, tapes, sessions, asof))
    qualified = {s for i, s in enumerate(names) if mature[i]}
    table = scores(rows, tapes, sessions, asof, qualified, include_value=include_value)
    blocked = {
        s
        for s in names
        if s not in qualified or prior["equal_variance_share"][s] >= RISK_CAP
    }
    goal = transfer(table, blocked=blocked, tilt=0.45)
    args = (rows, names, asof, cov, corr, mature)
    eq, risk = constrain(*args, goal)
    scale = risk["scale"]
    repair, count = _repair(names, cov, table, goal, eq, risk)
    if count:
        fixed, checked = constrain(*args, repair)
        gain = fsum((fixed[s] - eq[s]) * table[s]["combined"] for s in names)
        if gain > 1e-12:
            eq, risk = fixed, checked
        else:
            count = 0
    gross = prior["gross"]
    weights = {s: gross * eq[s] for s in names}
    if (
        not isclose(fsum(weights.values()), gross, abs_tol=1e-10)
        or any(eq[s] > 1 / n + 1e-10 for s in blocked)
        or any(
            not min(1 / n, goal[s]) - 1e-10 <= eq[s] <= max(1 / n, goal[s]) + 1e-10
            for s in names
        )
    ):
        raise ArithmeticError("Unfunded or out-of-bounds stock allocation")
    risk.update(
        initial_scale=scale,
        transfers=count,
        gross=gross,
        signals=table,
        eligible=prior["eligible"],
        breadth=prior["breadth"],
        defensive=prior["defensive"],
        equity_active_share=risk["active_share"],
        active_share=gross * risk["active_share"],
        annual_equity_te=risk["tracking_error"],
        tracking_error=gross * risk["tracking_error"],
        vol=gross * risk["vol"],
        equal_vol=gross * risk["equal_vol"],
        max_weight=max(weights.values()),
    )
    return old, prior, weights, risk
