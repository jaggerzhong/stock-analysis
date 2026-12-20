"""Synthetic monthly risk targets and daily review states."""

import json
from copy import deepcopy

import pytest

from analysis.investment_policy import decision, portfolio


def row(price=80, **changes):
    return {
        "price": price,
        "band": [60, 100, 120],
        "entry": [70, 90],
        "quality": True,
        **changes,
    }


def current(price=80, **changes):
    return {
        "symbol": "A.US",
        "currency": "USD",
        "state": "conditional",
        "legacy_state": "available",
        **row(price, **changes),
    }


def test_satellite_is_funded_by_its_own_name_only_and_keeps_market_reserve():
    weights = {"A": 0.10, "B": 0.08, **{f"C{i}": 0.09 for i in range(8)}}
    rows = {"A": row(121), "B": row(), **{f"C{i}": row() for i in range(8)}}
    first = portfolio(weights, rows)
    second = portfolio(weights, rows, first)
    for index, result in enumerate([first, second], 1):
        assert result["cash"] == pytest.approx(0.10 + 0.01 * index)
        assert result["withheld"] == pytest.approx(0.01 * index)
        assert result["gross"] + result["cash"] == pytest.approx(1)
        assert result["steps"]["A"] == index
        for s, w in weights.items():
            assert 0.8 * w <= result["weights"][s] <= w
            assert result["weights"][s] == w * result["multipliers"][s]
            if s != "A":
                assert result["weights"][s] == w
    assert portfolio({}, {}, first)["cash"] == 1


@pytest.mark.parametrize("bound", [70, 90])
def test_steps_saturate_and_only_recover_fully_inside_on_good_evidence(bound):
    previous = None
    for signal, step in (
        (row(120), 0),
        (row(121), 1),
        (row(121), 2),
        (row(121), 2),
        (row(101), 2),
        (row(69), 2),
        (row(100), 1),
        (row(91), 1),
        (row(bound, quality=False), 2),
        (row(bound), 1),
        (row(bound), 0),
        (row(bound), 0),
    ):
        previous = portfolio({"A": 0.1}, {"A": signal}, previous)
        assert previous["steps"]["A"] == step
        assert previous["multipliers"]["A"] == pytest.approx(1 - 0.1 * step)


@pytest.mark.parametrize(
    "incomplete",
    [
        {},
        row(band=None),
        row(entry=None),
        row(entry=[60, 101]),
        row(band=[70, 120, 100]),
        row(price=float("inf")),
        row(quality=1),
        row(legacy_state="frozen"),
        row(state="scenario"),
    ],
)
def test_missing_or_blocked_evidence_does_not_release_prior_reserve(incomplete):
    weights = {"A": 0.06}
    rows = {"A": incomplete}
    assert portfolio(weights, rows)["weights"] == weights
    prior = portfolio({"A": 0.1}, {"A": row(130)})
    prior = portfolio({"A": 0.1}, {"A": row(130)}, prior)
    result = portfolio(weights, rows, prior)
    assert result["steps"] == {"A": 2}
    assert "上月" in result["states"]["A"]
    assert result["weights"]["A"] == pytest.approx(0.048)
    assert portfolio(weights, {}, prior)["weights"] == result["weights"]


def test_deterministic_replay_serializes_state_and_ignores_future_outcomes():
    weights = {"A": 0.06, "B": 0.08}
    rows = {"A": row(130), "B": row(80)}
    prior = portfolio({"A": 0.1, "C": 0.1}, {"C": row(130)})
    original = deepcopy((weights, rows, prior))
    result = portfolio(weights, rows, prior)
    assert (weights, rows, prior) == original
    assert set(result["steps"]) == {"A", "B"}
    rows["B"].update(next_open=1000, realized_return=-1)
    assert (
        portfolio(dict(reversed(weights.items())), rows, json.loads(json.dumps(prior)))
        == result
    )
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_invalid_baseline_or_previous_state_rejected():
    for weights in (
        {"A": True},
        {"A": -0.01},
        {"A": float("nan")},
        {"A": 0.6, "B": 0.5},
    ):
        with pytest.raises(ValueError):
            portfolio(weights, {})
    for history in ({}, {"steps": {"A": True}}, {"steps": {"A": 3}}):
        with pytest.raises(ValueError):
            portfolio({"A": 0.1}, {}, history)
    with pytest.raises(ValueError):
        portfolio({"A": 0.1}, {"A": row(symbol="B")})


@pytest.mark.parametrize(
    "changes",
    [
        {"legacy_state": "frozen"},
        {"legacy_state": None},
        {"state": "review"},
        {"state": "scenario"},
        {"state": "tracking"},
        {"state": "missing"},
        {"quality": False},
        {"quality": None},
        {"entry": None},
        {"currency": "HKD"},
        {"price": 65},
    ],
)
def test_blocked_daily_rows_never_publish_levels_or_position_sizes(changes):
    result = decision(current(**changes), capital=10000)
    assert all(result[k] is None for k in ("trial", "add", "trim"))
    assert result["budget"]["cash_limit"] == 0
    assert result["budget"]["shares"] is None
    assert result["action"] and result["next"] and result["invalid"]
    assert result["actionable"] is result["execution"] is False


def test_shared_sector_limit_does_not_create_spendable_cash_or_override_price():
    for price in (70, 90):
        for cap in (None, 10000):
            result = decision(current(price), capital=cap)
            assert result["action"] == "试仓复核"
            assert all(result[k] for k in ("trial", "add", "trim", "invalid"))
            assert result["budget"]["sector_limit"] == cap
            assert result["budget"]["cash_limit"] is result["budget"]["shares"] is None
            assert result["execution"] is result["actionable"] is False
            assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert decision(current(120))["action"] == "等待入区"
    assert decision(current(121), capital=0)["action"] == "减仓观察"
    zero = decision(current(), capital=0)
    assert zero["budget"]["cash_limit"] == 0
    assert zero["trial"] is zero["add"] is None
    for amount in (float("inf"), -1, True):
        with pytest.raises(ValueError):
            decision(current(), capital=amount)
