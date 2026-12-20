"""Check missing-data neutrality, transfer limits and outcome isolation."""

from copy import deepcopy
from math import fsum

import pytest

from analysis.v27_risk import TRACKING_ERROR
from analysis.v29_selection import budget
from analysis.v211_selection import TRIALS, allocate, scores
from harness.tests.unit.test_v28_risk import NAMES, _panel
from harness.v211_metrics import _rank_test, verdict
from harness.v211_replay import CONFIRMED, _replay


def panel():
    rows, tapes, days, d = _panel(NAMES[:10])
    for row in rows:
        row["base"]["value"] = 99
    _, _, old, risk = budget(rows, tapes, days, d)
    p = {"updated": rows, "new_risk": risk, "asof": d, "pool": NAMES}
    return p, tapes, days, old


def test_sparse_eps_never_leaks_into_primary_or_growth_forecast():
    p, tapes, days, old = panel()
    data = {s: {} for s in NAMES}
    w, _, _ = allocate(p, tapes, days, data)
    for k in ("v211", "revision", "delivery", "analyst", "both_eps"):
        assert w[k] == pytest.approx(old)
    data[NAMES[0]]["eps"] = -0.5
    a, x, _ = allocate(p, tapes, days, data)
    assert a["v211"] == pytest.approx(old)
    assert x[NAMES[0]]["analyst"] == pytest.approx(x[NAMES[0]]["v211"] - 0.1)
    for s in NAMES[:3]:
        data[s]["revision"] = 1
    assert allocate(p, tapes, days, data)[0]["revision"] == pytest.approx(old)


def test_future_prices_no_impact_and_risk_rechecked():
    p, tapes, days, _ = panel()
    data = {
        s: {"revision": i, "delivery": i, "eps": 0.001} for i, s in enumerate(NAMES)
    }
    w, signals, limits = allocate(p, tapes, days, data)
    future = deepcopy(tapes)
    for v in future.values():
        v["2099-12-31"] = (1, 1e8)
    assert allocate(p, future, [*days, "2099-12-31"], data) == (w, signals, limits)
    assert signals[NAMES[-1]]["revision_rank"] == 1
    for k in TRIALS:
        assert limits[k]["tracking_error"] <= TRACKING_ERROR + 1e-10
        assert fsum(w[k].values()) == pytest.approx(p["new_risk"]["gross"])
        assert max(w[k].values()) <= 0.1 + 1e-10
        assert all(signals[s][k] <= 0 for s in NAMES[10:])


def test_cross_pool_contamination_and_invalid_data_rejected():
    p, _, _, _ = panel()
    with pytest.raises(ValueError):
        scores(p["updated"], p["new_risk"]["signals"], {})
    with pytest.raises(ValueError):
        scores(
            p["updated"],
            p["new_risk"]["signals"],
            {s: {"revision": float("nan")} for s in NAMES},
        )


def test_ties_at_boundary_and_zero_variance():
    rank = {"a": 1, "b": 1, "c": 2, "d": 3}
    move = {"a": 0.1, "b": 0.2, "c": 0.4, "d": 0.3}
    assert _rank_test(rank, move)["spread"] == pytest.approx(0.15)
    assert _rank_test(move, move)["ic"] == pytest.approx(1)
    assert _rank_test(rank, dict.fromkeys(rank, 0)) is None


@pytest.mark.parametrize("failure", ["annual", "stress", "interval", "rolling", "none"])
def test_stable_needs_all_checks(failure):
    tests = {
        k: {
            "models": {
                "v211": {"pass": True, "cagr": 0.2},
                "v210": {"cagr": 0.1},
                "matched_equal": {"cagr": 0.1},
            }
        }
        for k in ("no_sndk", "main", "no_sndk_20bp", "no_leaders")
    }
    summary = {
        "paired": {"p05": 0 if failure == "interval" else 0.1},
        "full_years": {"win_rate": 0.5 if failure == "annual" else 0.75},
        "rolling": {
            k: {"win_rate": 0.5 if failure == "rolling" else 0.6}
            for k in ("12", "24", "36")
        },
    }
    tests["no_sndk_20bp"]["models"]["v211"]["pass"] = failure != "stress"
    assert verdict(tests, summary, "v211")["stable"] == (failure == "none")


def test_v1_and_equal_cannot_trade_on_recovery_date():
    days = ["2023-12-29", "2024-01-02", "2024-01-03", "2024-01-04"]
    tapes = {s: {d: (100, 100) for d in days} for s in ("SPY.US", "X")}
    w = {k: {"X": 0.9} for k in CONFIRMED.values()}
    w.update(v1={"X": 1}, watchlist={"X": 1})
    p = {
        "entry": days[1],
        "asof": days[0],
        "pool": ["X"],
        "weights": w,
        "paths": {"confirmed": [{"asof": days[2], "entry": days[3], "stage": 1}]},
    }
    stats, nav, _ = _replay([p], tapes, days[-1])
    assert stats["months"] == 1 and len(nav) == 3
    for k, n in (("v1", 1), ("watchlist", 1), ("v210", 2), ("v211", 2)):
        assert stats["models"][k]["orders"] == n
        assert stats["models"][k]["cagr"] == pytest.approx(nav[-1][k] ** 12 - 1)


def test_flat_consensus_sensitivity_keeps_coverage_constant():
    p, tapes, days, _ = panel()
    data = {s: {"revision": i, "delivery": i, "eps": 0.03} for i, s in enumerate(NAMES)}
    first = allocate(p, tapes, days, data)[0]
    for v in data.values():
        v["eps"] = 0.0
    second = allocate(p, tapes, days, data)[0]
    assert first["neutral_eps"] == second["both_eps"]
    assert first["v211"] == second["v211"]


def test_second_exclusion_requires_first_exclusion():
    from harness.v211_exclusions import omissions

    with pytest.raises(ValueError, match="ex-SNDK"):
        omissions([{"pool": ["SNDK.US"]}], {"SPY.US": {}}, {})
