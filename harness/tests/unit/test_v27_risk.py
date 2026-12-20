"""Analytic return panels for benchmark-relative risk and decision-time checks."""

import json
from datetime import date, timedelta
from math import fsum, sqrt

import numpy as np
import pytest

from analysis.v26_risk import RISK_CAP, SECTOR
from analysis.v27_model import scores, transfer
from analysis.v27_risk import TRACKING_ERROR, budget


def _scenario(amplitude=0.01):
    # 63 orthogonal, zero-mean daily returns per issuer.
    sessions = [str(date(2024, 1, 1) + timedelta(days=i)) for i in range(64)]
    tapes, rows = {}, []
    for i, symbol in enumerate(sorted(SECTOR), 1):
        moves = amplitude * np.sin(2 * np.pi * i * np.arange(63) / 63)
        values = np.cumprod(np.r_[100, 1 + moves])
        tapes[symbol] = {d: (v, v) for d, v in zip(sessions, values)}
        sign = 1 if i % 2 else -1
        rows.append(
            {
                "symbol": symbol,
                "day": sessions[-1],
                "gap": sign * 0.1,
                "execution_score": sign,
                "active": True,
            }
        )
    return rows, tapes, sessions, sessions[-1]


@pytest.mark.parametrize("relative", [False, True])
def test_neutral_names_funding_and_risk_ledger(relative):
    rows, tapes, days, day = _scenario()
    rows[0]["active"] = False
    weights, info = budget(rows, tapes, days, day, relative=relative)
    assert weights == pytest.approx(transfer(scores(rows, relative=relative)))
    assert weights[rows[0]["symbol"]] == 0.05
    assert info["scale"] == 1
    assert fsum(weights.values()) == pytest.approx(1)
    assert min(weights.values()) >= 0 and max(weights.values()) <= 0.1
    assert info["active_share"] == pytest.approx(
        fsum(abs(v - 0.05) for v in weights.values()) / 2
    )
    assert info["equal_vol"] == pytest.approx(0.01 * sqrt(252 * 63 / (124 * 20)))
    assert fsum(info["variance_share"].values()) == pytest.approx(1)
    assert info["max_variance_share"] <= RISK_CAP
    assert info["inherited"] == info["short"] == []
    json.dumps(info, allow_nan=False)


def test_tracking_error_limit_matches_known_diagonal_covariance():
    rows, tapes, days, day = _scenario(amplitude=0.20)
    weights, info = budget(rows, tapes, days, day)
    predicted = (
        0.20
        * sqrt(252 * 63 / 124)
        * sqrt(fsum((w - 0.05) ** 2 for w in weights.values()))
    )
    assert 0 < info["scale"] < 1
    assert predicted == pytest.approx(TRACKING_ERROR)
    assert info["tracking_error"] == pytest.approx(predicted)


def test_sector_and_cross_sector_cluster_budgets():
    rows, tapes, days, day = _scenario()
    fuel = {s for s in SECTOR if SECTOR[s] == "power_fuel"}
    for r in rows:
        r["execution_score"] = r["gap"] = 1 if r["symbol"] in fuel else -1
    raw = transfer(scores(rows))
    assert fsum(raw[s] for s in fuel) > 0.25
    weights, info = budget(rows, tapes, days, day)
    assert fsum(weights[s] for s in fuel) == pytest.approx(0.25)
    assert 0 < info["scale"] < 1
    cluster = {"GOOGL.US", "MRVL.US", "SNDK.US", "WMB.US", "FIX.US"}
    for s in cluster:
        tapes[s] = tapes["GOOGL.US"]
    for r in rows:
        r["execution_score"] = r["gap"] = 1 if r["symbol"] in cluster else -1
    weights, info = budget(rows, tapes, days, day)
    (group,) = [g for g in info["groups"] if g["group"] == "correlated"]
    assert sorted(cluster) == group["symbols"]
    assert group["weight"] == pytest.approx(group["cap"])
    assert fsum(weights[s] for s in cluster) == pytest.approx(0.25)


@pytest.mark.parametrize("short", [False, True])
def test_no_extra_weight_for_inherited_risk_or_short_history(short):
    rows, tapes, days, day = _scenario()
    name = "SNDK.US"
    for r in rows:
        r["execution_score"] = r["gap"] = 1 if r["symbol"] == name else -1
    if short:
        tapes[name] = {d: tapes[name][d] for d in days[-10:]}
    else:
        tapes[name] = _scenario(0.2)[1][name]
    assert transfer(scores(rows))[name] > 0.05
    weights, info = budget(rows, tapes, days, day)
    assert weights == pytest.approx(dict.fromkeys(tapes, 0.05))
    if short:
        assert info["short"] == [name]
    else:
        assert info["equal_variance_share"][name] > RISK_CAP
        assert info["inherited"] == [name]
        assert (
            info["variance_share"][name] <= info["equal_variance_share"][name] + 1e-10
        )


def test_future_prices_open_and_outcomes_do_not_change_allocation():
    rows, tapes, days, day = _scenario()
    expected = budget(rows, tapes, days, day, relative=True)
    for row in rows:
        row["forward_return"] = -0.99
    for tape in tapes.values():
        tape["2023-12-31"] = (0, -1)
        tape[day] = (float("nan"), tape[day][1])
        tape["2024-04-01"] = (None, float("nan"))
    extended = ["2023-12-31", *days, "2024-04-01"]
    assert budget(rows[::-1], tapes, extended, day, relative=True) == expected


def test_missing_decision_close_invalid_universe_and_short_panel_stop_sizing():
    rows, tapes, days, day = _scenario()
    for subset in (rows[:9], [*rows[1:], {**rows[0], "symbol": "UNKNOWN.US"}]):
        with pytest.raises(ValueError):
            budget(subset, tapes, days, day)
    with pytest.raises(ValueError):
        budget(rows, tapes, days, days[-2])
    with pytest.raises(ValueError):
        budget(rows, tapes, days[1:], day)
    with pytest.raises(ValueError):
        budget(rows, tapes, [*days, day], day)
    tapes["NVDA.US"].pop(day)
    with pytest.raises(ValueError):
        budget(rows, tapes, days, day)
