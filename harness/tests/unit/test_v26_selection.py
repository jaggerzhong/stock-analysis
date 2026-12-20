"""Signals, margin sensitivity, calibration and period-specific safeguards."""

from math import fsum

import pytest

from analysis.v26_ceiling import TAX
from analysis.v26_margins import margin_bridge
from analysis.v26_selection import execution_score, identify, target
from harness.v26_diagnostics import relative, stress_limit
from harness.v26_replay import contribution


def model(g=0.10, quality="full"):
    return {
        "status": "ok",
        "quality": quality,
        "horizons": {
            n: {"base_growth": g, "implied_growth": 0.03, "upper_value": 45}
            for n in ("3", "5")
        },
    }


def test_dates_and_missing_evidence():
    q = {"end": "2026-06-30", "filed": "2026-08-02", "fcf": 25}
    data = {"symbol": "A", "day": "2026-08-02", "qs": [q], "context": {}}
    with pytest.raises(ValueError):
        execution_score(data, [])
    data["day"] = "2026-08-03"
    x = execution_score(data, [])
    assert (
        x["execution_score"] == 0.20
        and x["guide_gap"] is None
        and x["margin_score"] is None
    )


def test_price_excludes_known_overrun_and_partial_cannot_overweight():
    assert identify(model(), 51, {"execution_score": 1})["signal"] < 0
    assert identify(model(quality="partial"), 31, {"execution_score": 1})["signal"] == 0
    assert identify(model(), 31, {"execution_score": 1})["state"] == "positive_both"
    assert identify(model(), 31, {"execution_score": -0.1})["state"] == "weak_delivery"


def test_missing_inverse_excluded():
    m = model()
    m["horizons"]["3"]["implied_growth"] = None
    out = identify(m, 31, {"execution_score": 1})
    assert out["signal"] == 0 and out["gap3"] is None and out["gap_score"] is None


def test_neutral_score_weights_and_duplicate_symbols():
    xs = [{"symbol": s, "signal": v} for s, v in zip("abcd", [0.5, 0.0, -0.7, -0.3])]
    w = target(xs)
    assert w["b"] == 0.25 and w["a"] > 0.25 > w["d"] > w["c"] > 0
    assert fsum(w.values()) == pytest.approx(1.0)
    assert target(xs[1:]) == dict.fromkeys("bcd", 1 / 3)
    with pytest.raises(ValueError):
        target(xs + [xs[0]])


def test_relative_excludes_future_and_missing():
    rows = [
        {
            "symbol": s,
            "gap3": i * 0.2,
            "gap5": i * 0.2,
            "asof": "2025-09-30",
            "model": {"quality": "full"},
            "execution_score": 0.1 if i != 4 else -0.5,
        }
        for i, s in enumerate("abcde")
    ]
    w, r = relative(rows)
    assert r["a"] == -1 and r["e"] == 1 and w["e"] == 0.2 and w["d"] > 0.2
    rows[-1]["asof"] = "2025-10-31"
    with pytest.raises(ValueError):
        relative(rows)


def test_prior_residuals_are_strictly_earlier_excluding_issuer():
    sample = [
        {
            "symbol": str(i % 6),
            "outcome": "reported",
            "actual_filed": ["2021-02-02"],
            "years": 3,
            "quarters": 4,
            "upper_op": 100,
            "actual_op": 200,
            "upper_sales": 1000,
        }
        for i in range(12)
    ]

    def test_at(day, s="new"):
        return stress_limit(sample, day, s, 3, 2000, 200)

    assert test_at("2021-02-02")["stress_op"] is None
    assert test_at("2021-02-03", "5")["seen"] == 10
    assert test_at("2021-02-03")["stress_op"] == pytest.approx(400)
    assert stress_limit(sample, "2024-10-01", "new", 5, 2000, 200)["stress_op"] is None


def test_fixed_margin_cash_bridge():
    x = {
        "reported_margin": 0.5,
        "discount": 0.10,
        "dilution": 0.0,
        "annual_sales": 100,
        "shares": 1,
    }
    path = {
        "base_steps": [0, 0, 0],
        "base_terminal_growth": 0,
        "base_margin": 0.2,
        "base_value": 0.2 * 100 * (1 - TAX) / 0.1,
    }
    b = margin_bridge(x, path, path["base_value"] * 2, "base")
    assert b["required_margin"] == pytest.approx(0.4)
    assert b["hold_then_normalize_value"] > b["margin_fade_value"] > path["base_value"]
    assert not margin_bridge(x, path, path["base_value"] * 10, "base")[
        "possible_by_margin_alone"
    ]


def test_portfolio_reconciliation_includes_trading_fees():
    p = contribution(
        [{"entry": "d1", "k": {"S": 1.0}}],
        "k",
        {"S": {"d1": (10.0, 12.0)}},
        "d1",
        0.001,
        1.2 * 0.999 / 1.001,
    )
    assert p["fees"] < 0 and fsum(p.values()) == pytest.approx(1.2 * 0.999 / 1.001 - 1)
