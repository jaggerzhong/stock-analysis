"""Synthetic portfolio checks, independent of the research archive."""

from copy import deepcopy
from math import fsum

import numpy as np
import pytest

from analysis.v26_risk import RISK_CAP
from analysis.v27_risk import TRACKING_ERROR
from analysis.v29_recovery import release, signals
from analysis.v29_selection import _repair, budget, scores
from harness.ab_turnover import trade
from harness.tests.unit.test_v28_risk import NAMES, _panel
from harness.v29_replay import REGULAR, _check, _test, assess


def market(n):
    days = [f"2022-01-{i + 1:02d}" for i in range(30)]
    members = list("abcdefghij")
    tapes = {
        s: {
            d: (100, 100 + (i if s in members[:n] + ["SPY.US"] else -i))
            for i, d in enumerate(days)
        }
        for s in members + ["SPY.US"]
    }
    return tapes, days, members


@pytest.mark.parametrize("up,stages", [(4, []), (5, [1]), (6, [1, 2])])
def test_breadth_confirmation_and_one_step_per_open(up, stages):
    tapes, days, members = market(up)
    events = signals(tapes, days, 19, 29, members)
    assert [e["stage"] for e in events] == stages
    for event in events:
        i = 19 + event["stage"]
        assert (event["asof"], event["entry"]) == (days[i], days[i + 1])
    assert not signals(tapes, days, 19, 20, members)
    assert len(signals(tapes, days, 19, 21, members)) == min(1, len(stages))
    tapes["SPY.US"][days[20]] = (1, 1)
    assert not signals(tapes, days, 19, 22, members)


def test_signal_never_uses_the_execution_close_and_restashes_at_month_start():
    tapes, days, members = market(7)
    prior = signals(tapes, days, 19, 21, members)
    tapes["SPY.US"][days[21]] = (9, -100)
    assert signals(tapes, days, 19, 21, members) == prior
    with pytest.raises(ValueError):
        signals(tapes, days, 19, 22, members)
    with pytest.raises(ValueError):
        signals(tapes, days[:-1] + ["2022-02-01"], 19, 29, members)


@pytest.mark.parametrize("fee", [0.0, 0.0005, 0.002])
def test_cash_release_includes_fees_and_does_not_rebalance_drift(fee):
    weights = {"a": 0.45, "b": 0.45}
    move = {"a": 2.0, "b": 0.5}
    holdings = {"a": 0.9, "b": 0.225}
    cash = 0.1
    for stage, expected in ((1, 0.05), (2, 0)):
        w = release(weights, move, stage, fee)
        cash, positions, amount, cost = trade(cash, holdings, w, fee)
        assert amount + cost == pytest.approx(0.05)
        assert cash == pytest.approx(expected, abs=1e-12)
        assert all(positions[s] > holdings[s] for s in w)
        assert positions["a"] / positions["b"] == pytest.approx(4)
        holdings = positions
    with pytest.raises(ValueError):
        release({"a": 1.0}, {"a": 2}, 1, fee)


def test_rank_skips_recent_and_future_prices_and_preserves_guards():
    days = [f"{i:04d}" for i in range(255)]
    names = list("abcd")
    tapes = {
        s: {d: (10, 100 + j * i) for i, d in enumerate(days)}
        for j, s in enumerate(names)
    }
    rows = [
        {
            "symbol": s,
            "day": days[252],
            "active": True,
            "base": {"growth": 0.1, "value": 95},
            "upper": {"value": 100},
            "price": 100,
            "execution_score": 0.5,
        }
        for s in names
    ]

    def result():
        return scores(rows, tapes, days, days[252], names)

    x = result()
    assert x["d"]["combined"] == pytest.approx(0.30)
    for d in days[232:]:
        tapes["d"][d] = (1, 1)
    assert x == result()
    del tapes["a"][days[0]]
    assert result()["d"]["ranks"]["mom252"] == 0
    rows[-1]["price"] = 101
    assert result()["d"]["combined"] == pytest.approx(0.025)
    rows[-1]["execution_score"] = 0
    assert result()["d"]["combined"] <= 0
    rows[-1]["active"] = False
    assert all(z["combined"] == 0 for z in result().values())


def test_pairwise_repair_keeps_blocked_group_and_uses_other_pair():
    names = [str(i) for i in range(20)]
    base = dict.fromkeys(names, 0.05)
    target = dict(base)
    for i in (0, 2):
        target[str(i)] += 0.01
        target[str(i + 1)] -= 0.01
    scores = {s: {"combined": target[s] - 0.05} for s in names}
    risk = {
        "scale": 0,
        "groups": [{"symbols": names[:1], "cap": 0.05, "equal": 0.05}],
        "equal_variance_share": base,
    }
    weights, count = _repair(names, np.eye(20) * 0.04, scores, target, base, risk)
    assert count and weights["0"] == 0.05 and weights["2"] == pytest.approx(0.06)
    assert fsum(weights.values()) == pytest.approx(1.0)


def test_budget_preserves_inactive_names_and_absolute_risk_controls():
    rows, tapes, days, asof = _panel(NAMES[:5], spy=-0.002)
    for r in rows:
        r["base"]["value"] = 90
    rows[0]["active"] = False
    original = deepcopy(rows)
    _, _, w, risk = budget(rows, tapes, days, asof)
    assert rows == original
    assert risk["gross"] == 0.9
    assert fsum(w.values()) == pytest.approx(0.9)
    assert w[NAMES[0]] == pytest.approx(0.9 / 20)
    assert risk["annual_equity_te"] <= TRACKING_ERROR + 1e-10
    for s, v in risk["variance_share"].items():
        assert v <= max(risk["equal_variance_share"][s], RISK_CAP) + 1e-10


def test_event_count_does_not_change_annualization_or_control_trading():
    days = ["2021-12-31"] + [f"2022-01-0{i}" for i in range(1, 7)]
    tapes = {s: {d: (10, 10) for d in days} for s in ("a", "SPY.US")}
    tapes["a"][days[-1]] = (10, 11)
    weights = {k: {"a": 0.9} for k in (*REGULAR, "unpriced")}
    p = {
        "asof": days[0],
        "entry": days[1],
        "pool": ["a"],
        "weights": weights,
        "qualified": [],
        "events": [
            {"stage": i, "asof": days[i + 1], "entry": days[i + 2]} for i in (1, 2)
        ],
    }
    x, daily, monthly, entries = _test([p], days[-1], tapes, bp=0)
    assert len(monthly) == 1 and len(entries) == 3
    a = x["models"]["v29"]
    assert a["cagr"] == pytest.approx(1.10**12 - 1)
    assert a["months"] == 1 and a["orders"] == 3
    assert daily[-1]["v28"] == pytest.approx(1.09)
    _check(daily, daily)
    with pytest.raises(ValueError):
        _check(daily, [*daily[:-1], dict(daily[-1], v1=0)])


def test_stability_requires_all_checks():
    tests = {
        name: {"models": {"v29": {"pass": True}}}
        for name in ("main", "20bp", "no_sndk", "no_leaders")
    }
    s = {
        "rolling": {k: {"win_rate": 0.6} for k in ("12", "24", "36")},
        "full_years": {"win_rate": 0.75},
        "paired": {"p05": 0.0001},
    }
    assert assess(tests, s)["stable"]
    s["rolling"]["36"]["win_rate"] = 0.5
    assert not assess(tests, s)["stable"]
    s["rolling"]["36"]["win_rate"] = 1
    tests["no_sndk"]["models"]["v29"]["pass"] = False
    assert not assess(tests, s)["stable"]
