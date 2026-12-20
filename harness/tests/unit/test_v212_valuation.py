"""Check economic direction, vintage alignment and research fallbacks."""

from copy import deepcopy

import pytest

from analysis.v212_valuation import estimate, ratio
from harness.v212_replay import _check, _line, divergence


def sample(symbol="MSFT.US"):
    revenue = 1000 * 1.15**5
    return {
        "status": "ok",
        "quality": "full",
        "symbol": symbol,
        "day": "2023-05-31",
        "price": 50.0,
        "shares": 50.0,
        "debt": 30.0,
        "discount": 0.1,
        "reported_margin": 0.35,
        "execution_score": 0.2,
        "assumptions": {
            "dilution": 0.01,
            "sales_to_capital": 2.0,
            "first_growth": 0.15,
        },
        "base": {
            "value": 110.0,
            "sales3": 1500.0,
            "op3": 600.0,
            "sales5": revenue,
            "growth": 0.15,
            "op5": 0.5 * revenue,
        },
        "upper": {"value": 200.0},
        "cash_periods": 4,
        "positive_cash": 4,
        "active": True,
        "drivers": {"mode": "anchored"},
    }


def test_quote_independence_and_share_basis():
    r = sample()
    first = estimate(r, 250)
    assert first == estimate(dict(r, price=10, active=False), 250)
    assert first["sales"] == pytest.approx(1000)
    assert first["base"]["margin5"] == pytest.approx(0.37)
    assert first["band"] == sorted(first["band"])
    split = estimate(dict(r, shares=400, base=dict(r["base"], value=110 / 8)), 250)
    for field in ("base", "bear", "bull"):
        assert split[field]["value"] * 8 == pytest.approx(first[field]["value"])
    assert split["check"] * 8 == pytest.approx(first["check"])
    assert split["spread"] == pytest.approx(first["spread"])


def test_cash_shortfall_is_a_floor_and_expires():
    full, short = [estimate(sample(), x) for x in (280, 30)]
    assert full["base"]["investment1"] == pytest.approx(75.0)
    assert short["base"]["investment1"] == pytest.approx(1150 * 0.25)
    assert full["base"]["value"] > short["base"]["value"]
    assert full["base"]["fcff3"] == short["base"]["fcff3"]
    assert short["check"] == full["check"]
    assert full["relief"] == 0.10 and short["relief"] == 0.05
    assert full["probe_entry"][1] == full["band"][1]
    assert full["new_entry"][0] == full["value_entry"][0]
    assert full["new_entry"][1] > full["value_entry"][1]
    assert estimate(sample(), -10)["relief"] == 0


def test_no_memory_peak_perpetuity_or_loosening():
    r = dict(sample("SNDK.US"), reported_margin=0.7)
    v = estimate(r, 400)
    assert v["base"]["margin5"] == 0.2
    assert v["base"]["fcff3"] + v["base"]["investment3"] == pytest.approx(
        0.16 * v["base"]["sales3"]
    )
    assert v["relief"] == 0 and v["probe_entry"] == v["new_entry"]


@pytest.mark.parametrize(
    "change",
    [
        {"quality": "partial"},
        {"reported_margin": 0},
        {"status": "pending"},
        {"symbol": "DUK.US"},
        {"cash_periods": 3},
    ],
)
def test_excludes_partial_or_unsuitable(change):
    assert estimate(dict(sample(), **change), 250) is None


def test_missing_or_invalid():
    assert estimate(sample(), None) is None
    with pytest.raises(ValueError):
        estimate(sample(), float("nan"))
    with pytest.raises(ValueError):
        estimate(dict(sample(), shares=0), 250)
    with pytest.raises(ValueError):
        ratio(10, -2)
    for change in ({"drivers": {}}, {"positive_cash": 2}, {"execution_score": 0}):
        v = estimate(dict(sample(), **change), 250)
        assert v["relief"] == 0 and v["new_entry"] == v["value_entry"]
    v = estimate(dict(sample(), discount=0.19), 250)
    assert v["new_entry"] is None and v["old_entry"] and v["probe_entry"] is None


def test_only_valuation_changes_and_alignment_enforced():
    r = sample()
    frozen = deepcopy(r)
    args = (
        {"asof": r["day"], "entry": "2023-06-01"},
        r,
        {
            "revenue": "1000",
            "filed": "2023-04-30",
            "entry": "2023-06-01",
            "shares_m": "50",
            "bounded": "False",
            "fcf_ttm": "250",
            "reason": "ok",
        },
        {r["symbol"]: {r["day"]: (0, r["price"])}},
    )
    updated, row = _line(*args)
    assert r == frozen and updated["base"]["growth"] == r["base"]["growth"]
    assert updated["base"]["value"] != r["base"]["value"]
    assert divergence([row, {"paired": False}])["n"] == 1
    for change in ({"filed": r["day"]}, {"revenue": "2000"}, {"bounded": "True"}):
        with pytest.raises(ValueError):
            _line(args[0], r, dict(args[2], **change), args[3])
    x = {
        "day": "2022-01-03",
        "v211": 1.0,
        "v1": 1.0,
        "watchlist": 1.0,
        "matched_equal": 1.0,
    }
    _check([x], [x])
    with pytest.raises(ArithmeticError):
        _check([x], [dict(x, v211=0.999)])


def test_realizations_use_first_vintage_and_unique_issuer_quarter():
    from harness.v212_replay import _realized

    log = {
        "symbol": "MSFT.US",
        "paired": True,
        "asof": "2022-04-29",
        "new_sales3": 120,
        "old_sales3": 140,
        "old_margin3": 0.4,
        "new_margin3": 0.3,
    }
    origin = {
        "end": "2022-03-31",
        "revenue": "80",
        "operating": "20",
        "filed": "2022-04-25",
    }
    later = {
        "end": "2025-03-31",
        "revenue": "100",
        "operating": "30",
        "filed": "2025-04-11",
    }
    obs = {
        ("2022-04-29", "MSFT.US"): origin,
        ("2022-05-31", "MSFT.US"): origin,
        ("2025-04-30", "MSFT.US"): later,
        ("2025-05-30", "MSFT.US"): dict(later, revenue="123"),
    }
    summary, rows = _realized([dict(log, asof="2022-05-31"), log], obs)
    assert (
        len(rows) == 1 and rows[0]["sales"] == 100 and rows[0]["asof"] == "2022-04-29"
    )
    assert summary["all"]["new_sales"]["medae"] == pytest.approx(0.20)
    assert summary["all"]["new_margin"]["medae"] == 0 and summary["NVDA.US"]["n"] == 0
