"""Synthetic execution prices. No live portfolio or return data."""

from copy import deepcopy
from math import fsum

import pytest

from harness.ab_turnover import simulate, trade
from harness.investment_orders import MODELS, orders
from harness.v210_replay import _orders

DATES = (
    "2021-12-31",
    "2022-01-03",
    "2022-01-04",
    "2022-01-05",
    "2022-01-06",
    "2022-01-07",
    "2022-01-10",
)


def monthly():
    return {
        "pool": ["A", "B"],
        "asof": DATES[0],
        "entry": DATES[1],
        "weights": {"v211": {"A": 0.6, "B": 0.3}, "candidate": {"A": 0.48, "B": 0.3}},
        "paths": {
            "confirmed": [
                {"stage": 1, "asof": DATES[2], "entry": DATES[3]},
                {"stage": 2, "asof": DATES[4], "entry": DATES[5]},
            ]
        },
    }


@pytest.fixture
def tapes():
    return {
        s: {d: (v, v + 1) for d, v in zip(DATES, values)}
        for s, values in {
            "A": [30, 10, 14, 24, 12, 6, 15],
            "B": [21, 20, 21, 8, 10, 30, 24],
            "SPY.US": [40] * len(DATES),
        }.items()
    }


@pytest.mark.parametrize("fee", [0, 0.0005, 0.002])
def test_fixed_cash_releases_keep_drift_and_valuation_reserve(tapes, fee):
    p = monthly()
    original = deepcopy(p)
    schedule = orders([p], tapes, fee)
    assert p == original
    assert [o["asof"] for o in schedule] == [DATES[i] for i in (0, 2, 4)]
    stats, ledger, _ = simulate(schedule, DATES[-1], tapes, fee, models=MODELS)
    assert [o["entry"] for o in ledger] == [DATES[i] for i in (1, 3, 5)]
    k = 0.78 / 0.9
    spend = 0.05 * k
    for model, initial in (
        ("candidate", {"A": 0.48, "B": 0.3}),
        ("risk_matched", {"A": 0.6 * k, "B": 0.3 * k}),
    ):
        assert schedule[0]["weights"][model] == pytest.approx(initial)
        units = {s: w / tapes[s][DATES[1]][0] for s, w in initial.items()}
        cash = 1 - 0.78
        for stage, day in enumerate((DATES[3], DATES[5]), 1):
            opening = {s: tapes[s][day][0] for s in units}
            before = {s: q * opening[s] for s, q in units.items()}
            cash, holdings, gross, cost = trade(
                cash, before, schedule[stage]["weights"][model], fee
            )
            assert cash == pytest.approx(1 - 0.78 - stage * spend)
            assert gross + cost == pytest.approx(spend)
            assert cost == pytest.approx(spend * fee / (1 + fee))
            for s, quantity in units.items():
                # Allocate this stage's net purchase according to drifting values.
                buy = (spend / (1 + fee)) * before[s] / fsum(before.values())
                expected = quantity + buy / opening[s]
                assert holdings[s] == pytest.approx(expected * opening[s])
                units[s] = expected
        assert cash == pytest.approx(1 - k)
        sale = fsum(q * tapes[s][DATES[-1]][1] for s, q in units.items())
        initial_nav = 1 / (1 + 0.78 * fee)
        assert stats[model]["final"] == pytest.approx(
            initial_nav * (cash + sale * (1 - fee))
        )
        assert stats[model]["cost"] == pytest.approx(
            initial_nav * fee * (0.78 + 2 * spend / (1 + fee) + sale)
        )


@pytest.mark.parametrize("fee", [0.0005, 0.002])
def test_no_haircut_matches_existing_v211_orders_and_daily_nav(tapes, fee):
    p = monthly()
    p["weights"]["candidate"] = dict(p["weights"]["v211"])
    baseline = _orders([p], tapes, fee, "confirmed", {m: "v211" for m in MODELS})
    actual = orders([p], tapes, fee)
    assert actual == baseline
    assert simulate(actual, DATES[-1], tapes, fee, models=MODELS) == simulate(
        baseline, DATES[-1], tapes, fee, models=MODELS
    )


def test_only_confirmed_events_and_only_execution_opens_affect_weights(tapes):
    p = monthly()
    expected = orders([p], tapes, 0.0005)
    tapes["A"][DATES[3]] = (24, 500)
    tapes["B"][DATES[5]] = (100, 10)
    assert orders([p], tapes, 0.0005)[:2] == expected[:2]
    p["paths"]["original"] = p["paths"].pop("confirmed")
    assert orders([p], tapes, 0.0005) == expected[:1]
    p["weights"]["v211"] = {"A": 0.6, "B": 0.4}
    p["weights"]["candidate"] = {"A": 0.48, "B": 0.4}
    assert len(orders([p], tapes, 0.0005)) == 1
    p["paths"]["confirmed"] = p["paths"]["original"]
    with pytest.raises(ValueError):
        orders([p], tapes, 0.0005)


def test_invalid_trade_sequence_or_budget_fails_closed(tapes):
    p = monthly()
    with pytest.raises(ValueError):
        orders([p, p], tapes, 0.0005)
    p["paths"]["confirmed"].pop(0)
    with pytest.raises(ValueError):
        orders([p], tapes, 0.0005)
    p = monthly()
    p["paths"]["confirmed"][1]["entry"] = DATES[-1]
    with pytest.raises(ValueError):
        orders([p], tapes, 0.0005)
    p = monthly()
    p["weights"]["candidate"]["A"] = 0.7
    with pytest.raises(ValueError):
        orders([p], tapes, 0.0005)
    tapes["A"][DATES[3]] = (0, 1)
    with pytest.raises(ValueError):
        orders([monthly()], tapes, 0.0005)
