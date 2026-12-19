from copy import deepcopy

import pytest

from analysis.ab_confirmation import allocate, classify
from harness.ab_review import describe, review
from harness.ab_validation import check, plans_for

DAY = "2026-01-30"


def candidate(signal="rpo", **kwargs):
    return {
        "price": 100,
        "new": 50,
        "leading": {
            "day": DAY,
            "families": ["orders"],
            "signals": [signal],
            "evidence": [],
        },
        "growth": {
            "eligible": False,
            "revenue_yoy": 0.1,
            "margin_change": 0.0,
            "acceleration": 0.0,
            **kwargs,
        },
    }


@pytest.mark.parametrize("signal", ["rpo", "backlog", "capex"])
def test_indirect_demand_needs_operating_confirmation(signal):
    assert classify(candidate(signal), strict=True) == "corroborated"
    assert classify(candidate(signal, revenue_yoy=0)) == "unconfirmed"
    assert classify(candidate(signal, margin_change=-0.002)) == "unconfirmed"
    row = candidate(signal, acceleration=-0.1)
    assert classify(row) == "corroborated"
    assert classify(row, strict=True) == "unconfirmed"
    assert (
        classify(candidate(signal, acceleration=-0.1, margin_change=-0.01), strict=True)
        == "conflict"
    )
    assert (
        classify(candidate(signal, acceleration=None, margin_change=-0.01)) == "missing"
    )
    assert classify({**candidate(signal), "new": 49.99}) == "valuation"


def test_direct_evidence_and_seasonality():
    for s in ("raise", "bookings"):
        assert classify(candidate(s, acceleration=-0.02), strict=True) == "direct"
        assert (
            classify(candidate(s, acceleration=-0.02, margin_change=-0.01))
            == "conflict"
        )
    row = candidate("outlook")
    row["leading"]["evidence"] = [{"signal": "outlook", "hit": True, "yoy_hit": False}]
    assert classify(row) == "unconfirmed"
    row["leading"]["evidence"][0]["yoy_hit"] = True
    assert classify(row) == "direct"


def test_match_cash_and_cap():
    eq = dict.fromkeys("ABC", 1 / 3)
    for d, stock in [
        ({"A": "conflict", "B": "growth"}, 0.85),
        ({"A": "conflict", "B": "conflict"}, 0.7),
        ({"A": "missing", "B": "unconfirmed"}, 1.0),
        ({"A": "growth", "B": "direct"}, 1.0),
    ]:
        allocation = allocate(eq, d)
        for k, w in allocation.items():
            assert sum(w.values()) == pytest.approx(
                1 if k == "confirmed_only" else stock
            )
            assert max(w.values()) <= 0.4 + 1e-12
    assert allocate(eq, {"A": "missing"})["revised"] == pytest.approx(eq)
    assert allocate({}, {})["revised"] == {}
    with pytest.raises(ValueError):
        allocate(eq, {"D": "growth"})


def test_gate_cannot_pass_on_a_tie_or_one_improvement():
    for gain, risk in [(0, 0.02), (0.1, 0), (-0.1, 0.01), (0.01, -0.03), (0.01, 0.02)]:
        x = check(
            {
                "equal": {"cagr": 0.07, "mdd": -0.2},
                "revised": {"cagr": 0.07 + gain, "mdd": -0.2 + risk},
            }
        )
        assert x["historical_pass"] == (gain > 0 and risk > 0)
        assert x["execution"] is False


def test_partial_rows_still_count_as_frozen_and_no_duplicate_ranking():
    close = {
        "valuation": {"price_date": DAY, "watchlist_assessments": []},
        "changes": {"rows": [{"symbol": "A", "state": "frozen"}]},
        "leading_signals": {"as_of": DAY, "rows": []},
        "valuation_lab": {
            "price_date": DAY,
            "rows": [{"symbol": "A", "gate_state": "frozen"}],
        },
    }
    saved = deepcopy(close)
    assert review(close)["frozen"] == ["A"]
    assert review(close)["pool"] == []
    assert close == saved
    close["changes"]["rows"] *= 2
    assert "重复" in review(close)["issue"]
    assert (
        "估值排序"
        in describe({"priorities": [{"symbol": "B", "reason": "估值排序"}]})[-1]
    )


def test_reject_duplicate_decisions():
    x = {"symbol": "A", "day": DAY}
    with pytest.raises(ValueError, match="Duplicate"):
        plans_for([], [x, x], {}, [])
