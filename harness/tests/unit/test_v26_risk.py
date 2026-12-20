"""Synthetic tests for risk sizing. No historical outcomes or returns are scored."""

import json
from datetime import date, timedelta
from math import fsum, sqrt

import numpy as np
import pytest

from analysis.v26_risk import (
    SECTOR,
    _clusters,
    _contributions,
    _parity,
    allocate,
)


def panel():
    names = sorted(SECTOR)
    days = [str(date(2000, 1, 1) + timedelta(days=i)) for i in range(70)]
    # Orthogonal returns isolate the effect of each budget.
    tapes = {}
    for i, s in enumerate(names, 1):
        moves = 0.01 * np.sin(2 * np.pi * i * np.arange(69) / 63)
        closes = np.cumprod(np.r_[100, 1 + moves])
        tapes[s] = {d: (v, v) for d, v in zip(days, closes)}
    return {s: 1 / len(names) for s in names}, tapes, days


def test_preserves_admissible_equal_weights_and_independent_risk_math():
    t, tapes, ds = panel()
    w, d = allocate(t, tapes, ds, ds[-1])
    assert w == pytest.approx(t)
    assert d["gross"] == pytest.approx(1)
    assert d["risk_contribution"] == pytest.approx(t)
    assert d["volatility"] == pytest.approx(0.01 * sqrt(252 * 63 / 124 / 20))
    assert not d["parity_fallback"]
    assert d["short_history"] == {}
    json.dumps(d, allow_nan=False)


def test_no_future_no_earlier_or_open_price_inputs():
    t, tapes, ds = panel()
    expected = allocate(t, tapes, ds[:66], ds[65])
    for tape in tapes.values():
        tape[ds[0]] = (None, -1)
        tape[ds[65]] = (None, tape[ds[65]][1])
        for day in ds[66:]:
            tape[day] = (None, float("nan"))
    reversed_target = dict(reversed(list(t.items())))
    assert allocate(reversed_target, tapes, tuple(ds), ds[65]) == expected


def test_industry_caps_and_recycling():
    t, tapes, ds = panel()
    group = [s for s in t if SECTOR[s] == "power_fuel"]
    t = {s: (0.2 if s in group else 0.2 / (len(t) - len(group))) for s in t}
    w, d = allocate(t, tapes, ds, ds[-1])
    assert d["gross_before_vol_limit"] == pytest.approx(1)
    assert fsum(w[s] for s in group) == pytest.approx(d["sector_weights"]["power_fuel"])
    assert max(d["sector_weights"].values()) <= 0.25 + 1e-10
    assert d["volatility"] <= d["equal_volatility"] + 1e-10
    assert max(w.values()) <= 0.10 + 1e-10


@pytest.mark.parametrize("size,cap", [(2, 0.15), (3, 0.20), (5, 0.25)])
def test_cluster_cap_is_independent_of_sector(size, cap):
    t, tapes, ds = panel()
    selected = ("MU.US", "TSLA.US", "GOOGL.US", "CEG.US", "FIX.US")[:size]
    for s in selected:
        tapes[s] = tapes[selected[0]]
    t = {s: 0.6 / size if s in selected else 0.4 / (len(t) - size) for s in t}
    w, d = allocate(t, tapes, ds, ds[-1])
    (cluster,) = d["clusters"]
    assert cluster["symbols"] == sorted(selected)
    assert cluster["cap"] == pytest.approx(cap)
    assert cluster["weight"] == pytest.approx(fsum(w[s] for s in selected))
    assert cluster["weight"] <= cap + 1e-10


def test_chains_do_not_force_unrelated_pairs_together():
    corr = np.array([[1, 0.85, 0.6], [0.85, 1, 0.8], [0.6, 0.8, 1]])
    assert _clusters(corr, [True] * 3) == [[0, 1]]


def test_single_hot_stock_cannot_consume_the_portfolio_risk_budget():
    t, tapes, ds = panel()
    for i, day in enumerate(ds):
        value = 115 if i % 2 else 100
        tapes["COIN.US"][day] = (value, value)
    w, d = allocate(t, tapes, ds, ds[-1])
    assert w["COIN.US"] < t["COIN.US"]
    assert fsum(d["risk_contribution"].values()) == pytest.approx(1)
    assert d["max_risk_contribution"] <= 0.125 + 1e-9


def test_infeasible_correlated_pool_keeps_cash_and_applies_volatility_ceiling():
    t, tapes, ds = panel()
    path = {day: (100, 80 if i % 2 else 120) for i, day in enumerate(ds)}
    w, d = allocate(t, dict.fromkeys(tapes, path), ds, ds[-1])
    assert d["gross_before_vol_limit"] == pytest.approx(0.25)
    assert fsum(w.values()) < 0.25
    assert d["cash"] == pytest.approx(1 - fsum(w.values()))
    assert d["volatility"] == pytest.approx(0.40)


def test_ipo_and_internal_gaps_use_proxy_without_bridging_gaps():
    t, tapes, ds = panel()
    tapes["SNDK.US"] = {ds[-1]: (100, 100)}
    del tapes["MU.US"][ds[-4]]
    w, d = allocate(t, tapes, ds, ds[-1])
    assert d["short_history"] == {"SNDK.US": 0, "MU.US": 61}
    assert d["status"] == "proxy_history"
    for s in d["short_history"]:
        assert 0 < w[s] <= 0.025 + 1e-10
        assert d["risk_contribution"][s] > 0
    json.dumps(d, allow_nan=False)


def test_cold_start_cannot_imply_zero_risk():
    t, tapes, ds = panel()
    w, d = allocate(t, tapes, ds, ds[30])
    assert not any(w.values())
    assert d["status"] == "no_mature_history"
    assert d["volatility"] is None and d["cash"] == 1
    json.dumps(d, allow_nan=False)


def test_parity_fallback_maintains_limits():
    cov = np.diag(np.arange(1, 15, dtype=float))
    g = [0, 1, 2, 3]
    w = _parity(cov, np.full(14, 0.10), [(g, 0.20)])
    assert w[g].sum() <= 0.20 + 1e-10
    assert np.max(w) <= 0.10 + 1e-10
    assert _contributions(w, cov) == pytest.approx(np.full(14, 1 / 14))


def test_malformed_allocations_and_missing_close_rejected():
    t, tapes, ds = panel()
    with pytest.raises(ValueError):
        allocate({**t, "MU.US": -0.1}, tapes, ds, ds[-1])
    with pytest.raises(ValueError):
        allocate(t, tapes, ds, "2001-01-01")
    del tapes["GOOGL.US"][ds[-1]]
    with pytest.raises(ValueError):
        allocate(t, tapes, ds, ds[-1])
