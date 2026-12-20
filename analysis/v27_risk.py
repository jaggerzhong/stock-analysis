"""Benchmark-relative research sleeve. Absolute limits are evaluated separately."""

from math import fsum, sqrt

import numpy as np

from analysis.v26_risk import (
    NAME_CAP,
    RISK_CAP,
    SECTOR,
    SECTOR_CAP,
    _clusters,
    _contributions,
    _estimate,
    _history,
)
from analysis.v27_model import scores, transfer

TRACKING_ERROR = 0.03


def budget(rows, tapes, sessions, asof, *, relative=False, guard=False):
    """Constrain only the funded deviations. Never redistribute to unknown names."""
    if any(r["day"] != asof for r in rows):
        raise ValueError("Misaligned market and signal dates")
    table = scores(rows, relative=relative)
    names = sorted(table)
    n = len(names)
    if n < 10 or not set(names) <= set(SECTOR):
        raise ValueError("Incomplete equity risk universe")
    cov, corr, mature, _ = _estimate(_history(names, tapes, sessions, asof))
    if cov is None:
        raise ValueError("No complete return series")
    anchor = np.full(n, 1 / n)
    start = _contributions(anchor, cov)
    blocked = {s for i, s in enumerate(names) if start[i] >= RISK_CAP or not mature[i]}
    if guard:
        blocked.update(
            r["symbol"]
            for r in rows
            if r["active"] and r["price"] > r["upper"]["value"]
        )
    pre = transfer(table, blocked=blocked)
    return constrain(rows, names, asof, cov, corr, mature, pre)


def constrain(rows, names, asof, cov, corr, mature, pre):
    """Apply the same benchmark-relative limits to a fully funded allocation."""
    n = len(names)
    anchor = np.full(n, 1 / n)
    start = _contributions(anchor, cov)
    desired = np.array([pre[s] for s in names])
    groups = []
    for key in sorted({SECTOR[s] for s in names}):
        idx = [i for i, s in enumerate(names) if SECTOR[s] == key]
        groups.append((key, idx, SECTOR_CAP))
    for c in _clusters(corr, mature):
        groups.append(("correlated", c, min(0.25, 0.05 * (1 + len(c)))))
    initial = desired - anchor
    predicted = sqrt(max(0.0, initial @ cov @ initial))
    limit = min(1.0, TRACKING_ERROR / predicted) if predicted else 1.0
    # Solve linear name and group limits exactly before checking Euler risk.
    for _, idx, cap in groups:
        change = initial[idx].sum()
        if change > 1e-12:
            limit = min(limit, max(0.0, cap - anchor[idx].sum()) / change)
    for i, gain in enumerate(initial):
        if gain > 0:
            limit = min(limit, max(0.0, NAME_CAP - anchor[i]) / gain)
    tolerances = np.maximum(start, RISK_CAP)
    for i in range(20):
        scale = limit * (0.5**i) if i < 19 else 0.0
        w = anchor + scale * initial
        rc = _contributions(w, cov)
        if np.all(rc <= tolerances + 1e-10):
            break
    active = w - anchor
    te = sqrt(max(0.0, active @ cov @ active))
    if (
        not np.isfinite(rc).all()
        or np.any(rc > tolerances + 1e-10)
        or not np.isclose(w.sum(), 1.0)
        or np.any(w < 0)
        or np.max(w) > NAME_CAP + 1e-10
        or te > TRACKING_ERROR + 1e-10
        or any(
            not rows_by_name["active"]
            and abs(active[names.index(rows_by_name["symbol"])]) > 1e-10
            for rows_by_name in rows
        )
        or any(
            w[idx].sum() > max(cap, anchor[idx].sum()) + 1e-10 for _, idx, cap in groups
        )
    ):
        raise ArithmeticError("Unverified relative risk limits")
    weight = dict(zip(names, w.tolist()))
    info = {
        "day": asof,
        "scale": float(scale),
        "tracking_error": te,
        "active_share": fsum(abs(x) for x in active) / 2,
        "vol": sqrt(w @ cov @ w),
        "equal_vol": sqrt(anchor @ cov @ anchor),
        "max_weight": float(w.max()),
        "max_variance_share": float(rc.max()),
        "equal_variance_share": dict(zip(names, start.tolist())),
        "variance_share": dict(zip(names, rc.tolist())),
        "inherited": [s for i, s in enumerate(names) if rc[i] > RISK_CAP + 1e-9],
        "short": [s for i, s in enumerate(names) if not mature[i]],
        "groups": [
            {
                "group": k,
                "symbols": [names[i] for i in idx],
                "cap": cap,
                "equal": float(anchor[idx].sum()),
                "weight": float(w[idx].sum()),
            }
            for k, idx, cap in groups
        ],
    }
    return weight, info
