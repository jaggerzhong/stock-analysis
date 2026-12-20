"""V2.8 long-only equity simulation. The market overlay is applied last."""

from math import fsum

import numpy as np

from analysis.v25_delivery import valid
from analysis.v26_risk import (
    LOOKBACK,
    RISK_CAP,
    SECTOR,
    _contributions,
    _estimate,
    _history,
)
from analysis.v27_model import transfer
from analysis.v27_risk import constrain


def _rank(values, s):
    return (
        sum(x < values[s] for x in values.values())
        - sum(x > values[s] for x in values.values())
    ) / (len(values) - 1)


def _selection(items, trailing):
    # Missing evidence cannot change the ranks of companies with complete evidence.
    names = sorted(s for s in trailing if items[s]["active"])
    out = {s: {"combined": 0.0} for s in items}
    if len(names) < 4:
        return out
    fields = {
        "growth": {s: items[s]["base"]["growth"] for s in names},
        "gap": {s: items[s]["gap"] for s in names},
        "quality": {s: items[s]["execution_score"] for s in names},
        "return": {s: trailing[s] for s in names},
    }
    if not all(valid(v) for m in fields.values() for v in m.values()):
        raise ValueError("Non-finite stock signal")
    for s in names:
        row = items[s]
        if (
            not all(valid(v) and v > 0 for v in (row["price"], row["upper"]["value"]))
            or abs(row["execution_score"]) > 1
        ):
            raise ValueError("Invalid price, upside or delivery score")
        ranks = {k: _rank(v, s) for k, v in fields.items()}
        raw = (
            0.35 * ranks["gap"]
            + 0.30 * ranks["quality"]
            + 0.20 * ranks["growth"]
            + 0.15 * ranks["return"]
        )
        expensive = row["price"] > row["upper"]["value"]
        if row["execution_score"] <= 0:
            raw = min(0.0, raw)
        elif raw > 0 and expensive:
            raw *= 0.5
        out[s] = {"combined": raw, "ranks": ranks, "above_upper": expensive}
    return out


def _trend(returns):
    prices = np.cumprod(1 + returns)
    return float(prices[-1] - 1), bool(prices[-1] > np.mean(prices) + 1e-12)


def budget(rows, tapes, sessions, asof):
    """Signal at the close, priced at a subsequent open by the simulator."""
    items = {r["symbol"]: r for r in rows}
    names = sorted(items)
    n = len(names)
    if (
        n < 10
        or n != len(rows)
        or not set(names) <= set(SECTOR)
        or any(r["day"] != asof for r in rows)
    ):
        raise ValueError("Invalid equity pool or signal date")
    if not {*names, "SPY.US"}.issubset(tapes):
        raise ValueError("Missing equity or market history")
    history = _history([*names, "SPY.US"], tapes, sessions, asof)
    spy = history[-1]
    if len(spy) != LOOKBACK or not np.isfinite(spy).all():
        raise ValueError("Missing market history")
    cov, corr, mature, _ = _estimate(history[:-1])
    if cov is None or sum(mature) < n / 2:
        raise ValueError("Insufficient return history")
    trend = {s: _trend(history[i]) for i, s in enumerate(names) if mature[i]}
    breadth = fsum(float(v[1]) for v in trend.values()) / len(trend)
    index = np.cumprod(1 + spy)
    defensive = bool(index[-1] < np.mean(index) - 1e-12 and breadth < 0.40)
    gross = 0.90 if defensive else 1.0
    table = _selection(items, {s: v[0] for s, v in trend.items()})
    start = _contributions(np.full(n, 1 / n), cov)
    blocked = {s for i, s in enumerate(names) if not mature[i] or start[i] >= RISK_CAP}
    target = transfer(table, blocked=blocked, tilt=0.45)
    equity, risk = constrain(rows, names, asof, cov, corr, mature, target)
    w = {s: gross * value for s, value in equity.items()}
    if (
        any(w[s] > gross / n + 1e-10 for s in blocked)
        or abs(fsum(w.values()) - gross) > 1e-10
    ):
        raise ArithmeticError("Risk sleeve is not funded")
    # Variance fractions and exposure groups are reported within the equity sleeve.
    risk.update(
        annual_equity_te=risk["tracking_error"],
        tracking_error=gross * risk["tracking_error"],
        equity_active_share=risk["active_share"],
        active_share=gross * risk["active_share"],
        vol=gross * risk["vol"],
        equal_vol=gross * risk["equal_vol"],
        max_weight=max(w.values()),
        gross=gross,
        breadth=breadth,
        defensive=defensive,
        eligible=len([s for s in table if "ranks" in table[s]]),
        spy_vs_mean=float(index[-1] / np.mean(index) - 1),
        signals=table,
    )
    return w, risk
