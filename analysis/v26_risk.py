"""Research-only, close-of-day risk budgets for the V2.6 equity basket.

Capital limits are fractions of total NAV. Risk contributions are signed Euler
fractions of portfolio variance. Apply these limits at decision time only.
"""

from bisect import bisect_right
from math import fsum, isclose, isfinite, sqrt

import numpy as np

LOOKBACK = 63
NAME_CAP = 0.10
SECTOR_CAP = 0.25
LINK = 0.75
SHRINKAGE = 0.25
RISK_CAP = 0.125
VOL_CAP = 0.40
EPS = 1e-10

# Economic exposures, fixed before evaluation. Unknown issuers share one bucket.
SECTORS = {
    "platforms": ("AAPL.US", "MSFT.US", "GOOGL.US"),
    "accelerators": ("NVDA.US", "AVGO.US", "MRVL.US"),
    "memory": ("MU.US", "SNDK.US"),
    "servers_networks": ("ANET.US", "COHR.US", "SMCI.US"),
    "power_fuel": ("BE.US", "CEG.US", "DUK.US", "WMB.US"),
    "facilities": ("ETN.US", "FIX.US", "VRT.US"),
    "mobility": ("TSLA.US",),
    "digital_assets": ("COIN.US",),
}
SECTOR = {s: group for group, members in SECTORS.items() for s in members}


def _history(names, tapes, sessions, asof):
    stop = bisect_right(sessions, asof)
    dates = list(sessions[max(0, stop - LOOKBACK - 1) : stop])
    if not dates or dates[-1] != asof or dates != sorted(set(dates)):
        raise ValueError(
            "Expected unique, ordered market sessions ending at the decision"
        )
    prices = np.full((len(names), len(dates)), np.nan)
    for i, symbol in enumerate(names):
        tape = tapes[symbol]
        for j, day in enumerate(dates):
            if day in tape:
                close = tape[day][1]
                if not isfinite(close) or close <= 0:
                    raise ValueError(f"Invalid adjusted close for {symbol} on {day}")
                prices[i, j] = close
        if not isfinite(prices[i, -1]):
            raise ValueError(f"Missing decision close for {symbol}")
    # Adjacent market sessions only. Never bridge a price gap or fill from tomorrow.
    return prices[:, 1:] / prices[:, :-1] - 1


def _estimate(returns):
    """Annual covariance, unshrunk correlation for clustering and proxy flags."""
    n = len(returns)
    count = np.isfinite(returns).sum(axis=1)
    vol = np.array(
        [
            np.nanstd(row, ddof=1) if count[i] >= 21 else 0.0
            for i, row in enumerate(returns)
        ]
    )
    mature = (count == LOOKBACK) & (vol > EPS)
    if not mature.any():
        return None, None, mature, count
    centered = returns[mature] - returns[mature].mean(axis=1, keepdims=True)
    factors = np.zeros_like(returns)
    factors[mature] = centered / np.linalg.norm(centered, axis=1, keepdims=True)
    if not mature.all():
        # Missing history carries the common factor and at least upper-quartile
        # peer volatility. Avoid giving IPOs credit for fictitious diversification.
        proxy = factors[mature].mean(axis=0)
        norm = np.linalg.norm(proxy)
        factors[~mature] = proxy / norm if norm > EPS else factors[mature][0]
        vol[~mature] = np.maximum(vol[~mature], np.quantile(vol[mature], 0.75))
    corr = np.clip(factors @ factors.T, -1, 1)
    shrunk = (1 - SHRINKAGE) * corr + SHRINKAGE * np.eye(n)
    return 252 * shrunk * np.outer(vol, vol), corr, mature, count


def _clusters(corr, mature):
    """Deterministic complete linkage avoids chaining via a single common name."""
    groups = [(i,) for i in range(len(mature)) if mature[i]]
    while True:
        best = None
        for i, left in enumerate(groups):
            for right in groups[i + 1 :]:
                similarity = min(corr[a, b] for a in left for b in right)
                key = (-similarity, left, right)
                if similarity >= LINK and (best is None or key < best):
                    best = key
        if best is None:
            break
        _, left, right = best
        groups.remove(left)
        groups.remove(right)
        groups.append(tuple(sorted(left + right)))
        groups.sort()
    return [list(g) for g in groups if len(g) > 1]


def _fill(target, caps, limits):
    """Grow in target proportions, freezing names when a nested limit binds."""
    w = np.zeros_like(target)
    active = target.copy()
    for _ in range(len(w) + 1):
        free = active > 0
        headroom = 1 - w.sum()
        if not free.any() or headroom <= EPS:
            break
        step = min(
            headroom / active.sum(), np.min((caps[free] - w[free]) / active[free])
        )
        for members, cap in limits:
            slope = active[members].sum()
            if slope:
                step = min(step, (cap - w[members].sum()) / slope)
        w += max(0.0, step) * active
        active[w >= caps - EPS] = 0
        for members, cap in limits:
            if w[members].sum() >= cap - EPS:
                active[members] = 0
    return w


def _contributions(w, cov):
    terms = w * (cov @ w)
    return terms / terms.sum()


def _parity(cov, caps, limits):
    """Fallback for unstable cap iterations. Positive roots solve w_i (Cw)_i = 1."""
    diagonal = np.diag(cov)
    w = 1 / np.sqrt(diagonal)
    for _ in range(256):
        for i, a in enumerate(diagonal):
            b = cov[i] @ w - a * w[i]
            root = sqrt(b * b + 4 * a)
            w[i] = 2 / (b + root) if b >= 0 else (root - b) / (2 * a)
        if np.max(np.abs(_contributions(w, cov) - 1 / len(w))) <= EPS:
            w *= min(
                1 / w.sum(), np.min(caps / w), *(cap / w[g].sum() for g, cap in limits)
            )
            return w
    raise ArithmeticError("Could not verify a risk-parity fallback")


def _budget(target, cov, caps, limits):
    """Cut overloaded names and recycle released capital subject to all limits."""
    adaptive = caps.copy()
    for _ in range(128):
        w = _fill(target, adaptive, limits)
        rc = _contributions(w, cov)
        over = rc > RISK_CAP + EPS
        if not over.any():
            return w, False
        adaptive[over] = w[over] * np.sqrt(RISK_CAP / rc[over])
    return _parity(cov, caps, limits), True


def allocate(target, tapes, sessions, asof):
    """Return a long-only allocation and serializable diagnostics at this close.

    A missing decision price is an error. A shorter or flat history is limited
    to half equal weight and excluded from correlation clustering. Without any
    mature risk observations the portfolio stays in cash.
    """
    names = sorted(target)
    n = len(names)
    if n * RISK_CAP < 1:
        raise ValueError("Too few stocks for the risk budget")
    if any(not isfinite(x) or x <= 0 for x in target.values()) or not isclose(
        fsum(target.values()), 1, abs_tol=1e-10
    ):
        raise ValueError("Expected a positive fully funded target")
    base = np.array([target[s] for s in names], dtype=float)
    cov, corr, mature, count = _estimate(_history(names, tapes, sessions, asof))
    sectors = {}
    for i, name in enumerate(names):
        sectors.setdefault(SECTOR.get(name, "unclassified"), []).append(i)
    caps = np.where(mature, NAME_CAP, min(0.5 / n, NAME_CAP))
    clusters = _clusters(corr, mature)
    limits = [(members, SECTOR_CAP) for members in sectors.values()]
    cluster_caps = [(g, min(0.25, 0.05 * (len(g) + 1))) for g in clusters]
    limits.extend(cluster_caps)

    parity = False
    if cov is None:
        w = np.zeros(n)
        rc = np.zeros(n)
        status = "no_mature_history"
        pre_scale = 0.0
        vol = equal_vol = vol_limit = None
    else:
        w, parity = _budget(base, cov, caps, limits)
        pre_scale = float(w.sum())
        equal_vol = sqrt(cov.mean())
        vol_limit = min(equal_vol, VOL_CAP)
        w *= min(1.0, vol_limit / sqrt(w @ cov @ w))
        vol = sqrt(w @ cov @ w)
        rc = _contributions(w, cov)
        if (
            np.any(w > caps + EPS)
            or any(w[g].sum() > cap + EPS for g, cap in limits)
            or rc.max() > RISK_CAP + 2 * EPS
            or vol > vol_limit + EPS
            or w.sum() > 1 + EPS
            or not np.isfinite(rc).all()
        ):
            raise ArithmeticError("Unverified allocation")
        status = "ok" if mature.all() else "proxy_history"
    gross = fsum(w)
    return dict(zip(names, w.tolist())), {
        "asof": asof,
        "status": status,
        "parity_fallback": parity,
        "gross": gross,
        "cash": max(0.0, 1 - gross),
        "gross_before_vol_limit": pre_scale,
        "volatility": vol,
        "equal_volatility": equal_vol,
        "vol_limit": vol_limit,
        "max_weight": float(w.max()),
        "name_caps": dict(zip(names, caps.tolist())),
        "max_risk_contribution": float(rc.max()),
        "risk_contribution": dict(zip(names, rc.tolist())),
        "short_history": {
            s: int(count[i]) for i, s in enumerate(names) if not mature[i]
        },
        "sector_weights": {sector: float(w[g].sum()) for sector, g in sectors.items()},
        "clusters": [
            {
                "symbols": [names[i] for i in g],
                "cap": cap,
                "weight": float(w[g].sum()),
                "min_corr": float(min(corr[i, j] for i in g for j in g if i < j)),
            }
            for g, cap in cluster_caps
        ],
    }
