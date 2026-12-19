"""Check price units, new allocations, the bridge, gaps and time isolation."""

from collections import defaultdict

import pytest

from analysis.inflection import sensitivity
from harness.inflection_backtest import denominator, forward, overlay, plans

D = "2026-11-19"
N = "2026-11-20"


def test_weighted_denominator_uses_only_one_filing_and_one_split():
    q = {
        "start": "2026-07-04",
        "end": "2026-10-02",
        "accession": "a",
        "filed": "2026-10-30",
        "fp": "Q1",
    }
    share = {**q, "val": 154000000}
    data = defaultdict(list, a=[share, {**share, "filed": "2026-12-01", "val": 1}])
    assert denominator("SNDK.US", D, q, data) == (154000000, "quarter")
    assert denominator("SNDK.US", N, q, data) == (1232000000, "quarter")
    data["a"].append({**share, "val": 40})
    assert denominator("SNDK.US", N, q, data) == (None, None)


def test_annual_proxy_explicit():
    q = {
        "start": "2026-07-01",
        "end": "2026-09-30",
        "accession": "a",
        "filed": "2026-10-30",
        "fp": "FY",
    }
    data = {"a": [{**q, "start": "2025-10-01", "val": 100}]}
    assert denominator("AAPL.US", D, q, data) == (100, "annual_proxy")
    assert denominator("AAPL.US", D, {**q, "fp": "Q3"}, data) == (None, None)


def example(gap, drop=(), occupied=None):
    equal = {s: 1 / 3 for s in "ABC"}
    old = [
        {
            "asof": D,
            "weights": {"equal": equal, "revised": equal},
            "decisions": occupied or {},
        }
    ]
    x = {
        "qualified": True,
        "old_anchor": None,
        "cash_positive": True,
        "price": 80,
        "ratio": 1.5,
        "discount": [75, 85],
    }
    universe = {D: {"SNDK.US": x, "MRVL.US": {**x, "ratio": 1.1}}}
    data = {"SNDK.US": {N: (gap, 10)}, "MRVL.US": {N: (80, 1000)}}
    return plans(old, universe, data, [D, N], drop)[0]


def test_split_and_gap_may_only_cancel_the_original_candidate():
    a = example(10)
    b = example(11)
    assert a["picks"]["discount"] == "SNDK.US"
    assert b["picks"]["discount"] is None
    assert a["picks"]["same_pool"] is None
    assert b["weights"]["discount"] == a["weights"]["old"]
    assert b["weights"]["new"] == a["weights"]["new"]
    assert a["weights"]["new"]["SNDK.US"] == pytest.approx(0.15)
    assert example(10, ["SNDK.US"])["picks"]["new"] == "MRVL.US"


def test_conflict_occupies_a_seat_and_the_cash_reserve_survives():
    p = example(10, occupied={"A": "conflict", "B": "direct"})
    assert p["weights"]["old"] == p["weights"]["new"]
    assert all(x is None for x in p["picks"].values())
    eq = {s: 1 / 3 for s in "ABC"}
    w = overlay({s: 0.85 / 3 for s in eq}, eq, "D")
    assert sum(w.values()) == pytest.approx(0.85)
    assert max(w.values()) <= 0.40
    assert max(overlay(eq, eq, "A").values()) == pytest.approx(0.40)


def test_incomplete_horizons_never_scored():
    sessions = [str(i) for i in range(126)]
    tape = {s: (10, 11) for s in sessions}
    out = forward("A", sessions[0], {"A": tape, "QQQ.US": tape}, sessions)
    assert out["r63"] == pytest.approx(0.10)
    assert "r126" not in out and "r252" not in out


def test_reverse_margin_is_diagnostic_only():
    info = {
        "symbol": "BE.US",
        "sales": 100,
        "shares": 10,
        "starting_margin": 0.25,
        "cash_rate": 0.85,
        "first_growth": 0.25,
        "band": [1, 2, 3],
    }
    test = sensitivity(info, 9999)
    assert test["above_full_margin"] and test["implied_margin"] is None
    price = test["normalized"][1]["value"]
    assert sensitivity(info, price)["implied_margin"] == pytest.approx(0.2, abs=0.0002)
    assert info["band"] == [1, 2, 3]
    assert sensitivity({}, 100) is None
