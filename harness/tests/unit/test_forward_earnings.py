"""Synthetic forward-earnings evidence. Money and shares use the same million scale."""

from datetime import date, timedelta

import pytest

from analysis.forward_earnings import (
    POLICY,
    coverage,
    guide_bridge,
    mature,
    plant_limit,
    project,
)

DAY = "2026-01-31"


@pytest.fixture
def quarters():
    return [
        {
            "end": end,
            "filed": filed,
            "revenue": 100,
            "prior_revenue": 100,
            "operating": 15,
            "fcf": -2,
        }
        for end, filed in (
            ("2025-12-31", "2026-01-30"),
            ("2025-09-30", "2025-10-30"),
            ("2025-06-30", "2025-07-30"),
            ("2025-03-31", "2025-04-30"),
        )
    ]


@pytest.fixture
def proof():
    return {
        "metrics": {"next_gaap_opex_usdm": [25, 30]},
        "next_sales": [130, 150],
        "gross": [0.4, 0.5],
        "demand": True,
        "supply": True,
        "dates": ["2026-01-30"],
    }


def evaluate(qs, ctx, symbol="BE.US", shares=10, day=DAY):
    result = project(symbol, day, qs, shares, ctx)
    assert result["execution"] is False
    if not result["eligible"]:
        assert result["stress"] is None
    return result


def test_bridge_uses_high_expenses_for_the_downside_and_preserves_losses():
    assert guide_bridge([100, 200], [0.4, 0.5], [35, 45]) == pytest.approx(
        [-5, 27.5, 65]
    )
    assert guide_bridge(100, 0.35, 30) == pytest.approx([5, 5, 5])
    assert guide_bridge(100, None, 30) is None
    assert guide_bridge(100, 0.5, None) is None


@pytest.mark.parametrize(
    "sales,gross,expense",
    [
        ([120, 100], 0.5, 20),
        (100, [0.5, 0.4], 20),
        (100, [40, 50], 20),
        (100, 0.4, [-10, 5]),
        (float("nan"), 0.5, 20),
        (100, 0.3, float("inf")),
    ],
)
def test_bridge_rejects_invalid_amounts_ratios_and_intervals(sales, gross, expense):
    with pytest.raises(ValueError):
        guide_bridge(sales, gross, expense)


@pytest.mark.parametrize("case", range(3))
def test_next_year_coverage_precedes_backlog_and_cannot_exceed_forecast(case):
    metrics = {
        "rpo_usdm": 2000,
        "rpo_12m_usdm": 300,
        "nbm_minimum_usdm": 12000,
        "nbm_guarantees_usdm": 800,
    }
    assert coverage(metrics, 5000, 1000, 0, case) == (300, "rpo_12m")
    assert coverage(metrics, 5000, 250, 0, case) == (250, "rpo_12m")
    credit, source = coverage({}, 500, 800, 100, case)
    assert source == "backlog_proxy"
    assert credit == pytest.approx(400 * POLICY["backlog_conversion"][case])
    assert coverage({}, 500, 800, 501, case)[0] == 0
    assert coverage({}, 500, 800, None, case)[0] == 0


@pytest.mark.parametrize("total", [None, 0, 100])
def test_contract_amount_must_reconcile_to_total(total):
    with pytest.raises(ValueError):
        coverage({"rpo_usdm": total, "rpo_12m_usdm": 150}, 500, 1000, 0, 1)


def test_explicit_zero_next_year_rpo_supersedes_a_longer_backlog():
    assert coverage({"rpo_usdm": 1000, "rpo_12m_usdm": 0}, 1000, 900, 30, 1)[0] == 0
    for broken in (False, -1, float("nan")):
        with pytest.raises(ValueError):
            coverage({"rpo_usdm": 1000, "rpo_12m_usdm": broken}, 1000, 900, 30, 1)


def test_capacity_is_a_ratio_and_requires_a_current_base():
    assert plant_limit({"target_capacity_mw": 1500}, 100, 1) is None
    assert plant_limit({"capacity_mw": 500}, None, 1) is None
    assert plant_limit({"capacity_mw": 500}, 100, 1) == 100
    for i, ramp in enumerate(POLICY["plant_ramp"]):
        assert (
            plant_limit({"capacity_mw": 500, "target_capacity_mw": 250}, 100, i) == 50
        )
        for base in (500, 5000):
            assert plant_limit(
                {"capacity_mw": base, "target_capacity_mw": 2 * base}, 100, i
            ) == pytest.approx(100 * (1 + ramp))


@pytest.mark.parametrize(
    "i,field,value",
    [
        (0, "filed", DAY),
        (1, "filed", "2026-02-10"),
        (3, "filed", "2025-03-31"),
        (2, "operating", True),
        (2, "revenue", 0),
    ],
)
def test_each_quarter_must_be_public_and_valid(quarters, proof, i, field, value):
    quarters[i][field] = value
    with pytest.raises(ValueError):
        evaluate(quarters, proof)


@pytest.mark.parametrize("late", [DAY, "2026-02-01"])
def test_evidence_is_not_available_on_its_publication_day(quarters, proof, late):
    proof["dates"].append(late)
    with pytest.raises(ValueError):
        evaluate(quarters, proof)


def test_duplicate_or_stale_quarter_blocks_pricing(quarters, proof):
    expiry = date.fromisoformat(quarters[0]["end"]) + timedelta(days=POLICY["age"] + 1)
    assert evaluate(quarters, proof, day=expiry.isoformat())["band"] is None
    quarters[2] = quarters[1].copy()
    assert evaluate(quarters, proof)["band"] is None


def test_short_history_needs_a_complete_gaap_bridge(quarters, proof):
    row = evaluate(quarters[:1], proof, symbol="MRVL.US")
    assert row["next_op"] == pytest.approx([22, 35.5, 50])
    assert row["ttm"] is None and row["band"]
    # A non-GAAP expense or margin must not complete the bridge.
    proof["metrics"] = {
        "next_nongaap_opex_usdm": [1, 2],
        "fy2028_non_gaap_gross_margin_pct": [90, 95],
    }
    incomplete = evaluate(quarters[:1], proof, symbol="MRVL.US")
    assert incomplete["next_op"] is None and incomplete["band"] is None


def test_negative_cash_is_retained_as_an_investment_cost(quarters, proof):
    proof.update(gross=[0.27, 0.30])
    row = evaluate(quarters, proof)
    assert row["fcf"] < 0 and row["first_op"] > 0
    growth_cost = (row["first_sales"] - row["ttm"]) / POLICY["sales_per_capital"][1]
    assert row["first_fcff"] == pytest.approx(
        row["first_op"] * (1 - POLICY["tax"]) - growth_cost
    )
    assert row["first_fcff"] < 0 and row["eligible"]
    assert 0 < row["stress"][0] < row["stress"][1] < row["band"][1]


def test_negative_guided_operating_income_withholds_valuation(quarters, proof):
    proof["metrics"]["next_gaap_opex_usdm"] = [70, 80]
    row = evaluate(quarters, proof)
    assert row["next_op"][1] < 0
    assert row["band"] is None and not row["eligible"]


def test_without_demand_no_promotion_on_customer_budget_or_single_signal(
    quarters, proof
):
    for ctx in (
        {"customer": True},
        {"orders": True, "customer": True},
        {"supply": True},
        {**proof, "supply": False, "demand": False},
    ):
        assert not evaluate(quarters, ctx)["eligible"]


def test_supplier_prepayments_design_opportunities_and_deposits_are_not_sales(
    quarters, proof
):
    base = evaluate(quarters, proof, symbol="MRVL.US")
    proof["metrics"].update(
        fy2027_supplier_capacity_prepayments_approx_usdm=2000,
        fy2028_foundry_assembly_test_commitments_usdm=2900,
        opportunities_over_count=50,
        nbm_guarantees_usdm=800,
        nbm_minimum_usdm=10000,
        customer_prepayments_usdm=800,
    )
    row = evaluate(quarters, proof, symbol="MRVL.US")
    assert row["paths"] == base["paths"]
    assert all(x["credited"] == 0 for x in row["paths"])


def test_supply_ceiling_conflicting_with_guidance_withholds_price(quarters, proof):
    proof["metrics"].update(capacity_mw=500, target_capacity_mw=100)
    result = evaluate(quarters, proof)
    assert result["band"] is None and not result["eligible"]


def test_explicit_negative_demand_overrides_inferred_growth(quarters):
    quarters[0]["revenue"] = 130
    baseline = evaluate(quarters, {"supply": True})
    weak = evaluate(quarters, {"supply": True, "demand": False})
    assert baseline["demand"] and baseline["alert"]
    assert weak["demand"] is False and not weak["alert"]
    assert not weak["eligible"]


def test_operating_growth_alone_does_not_override_negative_equity_value(
    quarters, proof
):
    before = evaluate(quarters, proof)
    mid = before["paths"][1]
    debt = before["shares"] * max(mid["earnings"], mid["dcf"]) + 1
    after = evaluate(quarters, {**proof, "net_debt": debt})
    assert after["first_op"] == before["first_op"] > 0
    assert after["paths"][1]["dcf"] < 0 and after["paths"][1]["earnings"] < 0
    assert not after["eligible"]


def test_fourth_quarter_and_following_fiscal_year_do_not_overlap(quarters, proof):
    quarters[0].update(end="2026-10-31", filed="2026-12-01")
    proof.update(dates=["2026-12-01", "2026-12-02"])
    proof["metrics"]["fy2028_revenue_floor_usdm"] = 800
    row = evaluate(quarters[:1], proof, symbol="MRVL.US", day="2026-12-03")
    # The first quarter is guided separately. Only three quarters come from FY28.
    assert row["paths"][1]["demand"] == pytest.approx(140 + 800 * 3 / 4)


def test_supply_and_demand_each_constrain_supported_sales(quarters, proof):
    proof["metrics"].update(
        capacity_mw=500, target_capacity_mw=500, rpo_usdm=5000, rpo_12m_usdm=1200
    )
    capped = evaluate(quarters, proof)
    for p in capped["paths"]:
        assert p["demand"] > p["sales"]
        assert p["sales"] == p["capacity_ceiling"] == capped["ttm"]
    proof["metrics"]["target_capacity_mw"] = 2000
    expanded = evaluate(quarters, proof)
    assert expanded["first_sales"] > capped["first_sales"]
    for p in expanded["paths"]:
        assert p["sales"] <= min(p["demand"], p["capacity_ceiling"])


def test_split_and_net_debt_do_not_change_the_earnings_forecast(quarters, proof):
    a = evaluate(quarters, proof, symbol="SNDK.US")
    b = evaluate(quarters, proof, symbol="SNDK.US", shares=80)
    c = evaluate(quarters, {**proof, "net_debt": 10}, symbol="SNDK.US")
    for x, y, z in zip(a["paths"], b["paths"], c["paths"]):
        assert x["operating"] == y["operating"] == z["operating"]
        assert y["value"] == pytest.approx(x["value"] / 8)
        assert z["value"] == pytest.approx(x["value"] - 1)


@pytest.mark.parametrize("shares", [None, 0, -1, float("inf"), True])
def test_a_signal_does_not_replace_a_valid_per_share_denominator(
    quarters, proof, shares
):
    row = evaluate(quarters, proof, shares=shares)
    assert row["alert"] and row["band"] is None


@pytest.mark.parametrize(
    "amounts", [(0, 10, 1), (100, 0, 1), (100, -8, 1), (100, None, 1), (100, 10, False)]
)
def test_mature_requires_positive_underlying_cash_and_shares(amounts):
    assert mature("MSFT.US", *amounts) is None


def test_mature_case_is_only_a_cash_diagnostic(quarters, proof):
    assert evaluate(quarters, proof, symbol="MSFT.US")["mature"] is None
    for q in quarters:
        q["fcf"] = 10
    result = evaluate(quarters, proof, symbol="MSFT.US")
    detail = result["mature"]
    assert detail == mature("MSFT.US", 400, 40, 10)
    assert detail["cash_margin"] == pytest.approx(0.1)
    assert detail["execution"] is False and result["band"] is None
    low, mid, high = detail["cash_only"]
    assert 0 < low < mid < high
    assert mature("MSFT.US", 400, 40, 20)["cash_only"] == pytest.approx(
        [v / 2 for v in (low, mid, high)], abs=0.01
    )
