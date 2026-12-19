"""Synthetic point-in-time quarters. All operating amounts and shares in millions."""

from datetime import date, timedelta

import pytest

from analysis.inflection import POLICY, assess

DAY = "2026-01-31"


@pytest.fixture
def quarters():
    # At all four thresholds simultaneously, despite an 8% margin below the old rule.
    return [
        {
            "end": end,
            "filed": filed,
            "revenue": sales,
            "prior_revenue": prior,
            "operating": op,
            "prior_operating": 75,
            "fcf": 70,
        }
        for end, filed, sales, prior, op in (
            ("2025-12-31", "2026-01-30", 1452, 1210, 116.16),
            ("2025-09-30", "2025-10-30", 1320, 1200, 79.20),
            ("2025-06-30", "2025-07-30", 1000, 1000, 65),
            ("2025-03-31", "2025-04-30", 1000, 1000, 65),
        )
    ]


def evaluate(quarters, *, symbol="BE.US", day=DAY, shares=100):
    result = assess(symbol, day, quarters, shares)
    assert result["execution"] is False
    if not result["qualified"]:
        assert result["discount"] is None
    return result


@pytest.mark.parametrize(
    "i, filed", [(0, DAY), (0, "2026-02-01"), (2, DAY), (3, "2025-03-31")]
)
def test_every_used_quarter_must_be_public_before_the_day(quarters, i, filed):
    quarters[i]["filed"] = filed
    with pytest.raises(ValueError):
        evaluate(quarters)


def test_max_age_counts_from_period_end(quarters):
    last = date.fromisoformat(quarters[0]["end"]) + timedelta(
        days=POLICY["max_age_days"]
    )
    assert evaluate(quarters, day=last.isoformat())["qualified"]
    stale = evaluate(quarters, day=(last + timedelta(days=1)).isoformat())
    assert not stale["alert"] and stale["band"] is None


def test_price_and_future_performance_do_not_change_the_model(quarters):
    base = evaluate(quarters)
    quarters[0].update(price=1, future_return=100, target=9999)
    assert evaluate(quarters) == base


@pytest.mark.parametrize(
    "days,valid",
    [(0, False), (79, False), (80, True), (102, True), (103, False), (182, False)],
)
def test_duplicate_or_missing_quarter_and_fiscal_week_tolerance(quarters, days, valid):
    end = date.fromisoformat(quarters[2]["end"]) - timedelta(days=days)
    quarters[3].update(
        end=end.isoformat(), filed=(end + timedelta(days=30)).isoformat()
    )
    assert evaluate(quarters)["qualified"] is valid


def test_growth_boundaries_and_two_independent_valuation_legs(quarters):
    r = evaluate(quarters)
    assert r["growth"] and r["confirmed"] and r["qualified"] and not r["old_growth"]
    assert [
        r[k] for k in ("yoy", "seq", "acceleration", "seq_margin")
    ] == pytest.approx([0.2, 0.1, 0.1, 0.02])
    assert r["first_growth"] == pytest.approx(0.075)
    assert r["first_sales"] == pytest.approx(4772 * 1.075)
    assert r["starting_margin"] == pytest.approx((325.36 / 4772 + 195.36 / 2772) / 2)
    assert r["cash_band"] == pytest.approx([14.439277, 30.403682, 63.373059])
    assert r["earnings_band"] == pytest.approx([9.9282205, 32.16455, 83.226104])
    assert r["band"] == [11.97, 31.27, 72.62]
    assert r["discount"] == [18.76, 21.89]


@pytest.mark.parametrize(
    "current, previous, alert",
    [
        ({"prior_revenue": 1452}, {"prior_revenue": 1500}, False),  # zero YoY
        ({"revenue": 1451, "prior_revenue": 1200}, {}, False),  # sequential below 10%
        ({}, {"prior_revenue": 1199}, False),  # acceleration below 10 pp
        ({"prior_revenue": 1211}, {"prior_revenue": 1250}, True),  # just below 20% YoY
        ({"operating": 116.15}, {}, True),  # margin improvement below 2 pp
    ],
)
def test_scenario_alone_cannot_authorize_a_discount(quarters, current, previous, alert):
    quarters[0].update(current)
    quarters[1].update(previous)
    r = evaluate(quarters)
    assert r["alert"] is alert
    assert r["band"] and not r["confirmed"] and not r["qualified"]


def test_sustained_growth_still_confirms_without_acceleration(quarters):
    quarters[0].update(operating=145.2, prior_operating=96.8)
    quarters[1]["prior_revenue"] = 1100
    r = evaluate(quarters)
    assert not r["growth"] and r["old_growth"] and r["qualified"]
    quarters[0]["prior_operating"] += 0.01
    assert not evaluate(quarters)["confirmed"]


@pytest.mark.parametrize(
    "i,field,value",
    [
        (0, "prior_revenue", 0),
        (1, "prior_revenue", None),
        (0, "prior_operating", float("nan")),
        (2, "operating", True),
        (3, "revenue", float("inf")),
    ],
)
def test_unusable_inputs_do_not_create_a_signal(quarters, i, field, value):
    quarters[i][field] = value
    r = evaluate(quarters)
    assert not r["alert"] and r["band"] is None


@pytest.mark.parametrize("field,value", [("operating", -260.36), ("fcf", -210)])
def test_four_quarter_totals_must_be_positive(quarters, field, value):
    quarters[-1][field] = value
    r = evaluate(quarters)
    assert r["confirmed"] and r["band"] is None


def test_zero_latest_margin_blocks_a_positive_trailing_year(quarters):
    quarters[0]["operating"] = 0
    r = evaluate(quarters)
    assert r["operating"] > 0 and r["fcf"] > 0
    assert r["alert"] and not r["confirmed"] and r["band"] is None


def test_one_negative_quarter_is_tolerated_and_cash_conversion_is_capped(quarters):
    quarters[0]["fcf"] = -10
    quarters[-1].update(operating=-10, fcf=500)
    r = evaluate(quarters)
    assert not r["cash_positive"] and r["qualified"]
    assert r["fcf"] == 630 and r["cash_rate"] == 1
    quarters[-1]["fcf"] *= 10
    assert evaluate(quarters)["band"] == r["band"]


def test_cash_data_required_only_for_valuation(quarters):
    assert not evaluate(quarters[:1])["alert"]
    for window in (quarters[:2], quarters[:3]):
        r = evaluate(window)
        assert r["confirmed"] and r["band"] is None


@pytest.mark.parametrize("i", range(4))
def test_each_cash_quarter_is_required(quarters, i):
    del quarters[i]["fcf"]
    r = evaluate(quarters)
    assert r["confirmed"] and r["band"] is None


def test_cash_and_profit_disagreement_blocks_midpoint(quarters):
    for q in quarters:
        q["fcf"] = 10
    r = evaluate(quarters)
    assert r["confirmed"] and r["fcf"] > 0 and r["band"] is None
    assert r["cash_band"][1] / r["earnings_band"][1] < POLICY["min_mid_ratio"]


def test_extreme_growth_capped_and_split_adjustment_applied_once(quarters):
    quarters[0]["prior_revenue"] = 300
    before = evaluate(quarters)
    after = evaluate(quarters, shares=200)
    assert after["first_growth"] == before["first_growth"] == POLICY["first_year_cap"]
    assert after["first_sales"] == before["first_sales"]
    for key in ("cash_band", "earnings_band", "band", "discount"):
        assert after[key] == pytest.approx([x / 2 for x in before[key]], abs=0.01)


@pytest.mark.parametrize("shares", [None, 0, -1, True, float("nan")])
def test_unverified_shares(quarters, shares):
    assert evaluate(quarters, shares=shares)["band"] is None


@pytest.mark.parametrize(
    "symbol", ["SNDK.US", "MRVL.US", "BE.US", "NVDA.US", "GOOGL.US"]
)
def test_supported_industries(quarters, symbol):
    assert evaluate(quarters, symbol=symbol)["qualified"]


@pytest.mark.parametrize("symbol", ["DUK.US", "COIN.US", "SPCX.US", "UNKNOWN.US"])
def test_no_fallback_for_unsupported_industries(quarters, symbol):
    r = evaluate(quarters, symbol=symbol)
    assert r["band"] is None and not r["qualified"]
