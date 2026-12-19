"""Stock replacement must release cash without treating it as fresh risk capacity."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from analysis.leaps_replacement import evaluate


@pytest.fixture
def plan():
    path = Path(__file__).resolve().parents[3] / "references" / "leaps-example.json"
    return json.loads(path.read_text())


def valuation(snapshot):
    row = {
        "price_date": snapshot["price_date"],
        "symbol": "DEMO.US",
        "current_price": snapshot["stock_price"],
        "action": "GET_ON_BOARD",
        "status": "below_range",
        "inputs": {"statement_currency": "USD"},
        "valuation_review": {"issuer_check": {"matched": True}},
        "independent_pricing_families": ["cash_flow", "earnings"],
        "data_quality_clean": True,
        "data_quality_warnings": [],
        "valuation_range": {"valuation_lower": 40},
        "continuity": {"state": "tracking"},
    }
    return {
        "watchlist_assessments": [row],
        "date": snapshot["price_date"],
        "assessment_date": snapshot["decision_at"],
    }


def test_release_is_cash_not_income(plan):
    result = evaluate(plan)
    assert result["status"] == "illustration"
    assert result["cash_above_floor_before"] == 3000
    assert result["funding_gap_before"] == 0
    assert result["existing_cash_covers_plan"] is True
    assert result["sale_proceeds_if_filled"] == 3500
    assert result["call_premium_at_risk"] == 1200
    assert result["net_release_if_filled"] == 2300
    assert result["exercise_cash_needed"] == 2500
    assert result["initial_time_value"] == 200
    assert result["immediate_bid_ask_loss"] == 20
    assert result["entry_delta_shares"] == 100
    assert result["full_share_stress"] == 120
    later = result["lower_review"]
    assert later["max_whole_shares"] == 20
    assert later["full_share_stress_after"] == 140
    assert later["delta_shares_after"] == 105
    assert later["remaining_after_if_filled"] == 1700
    paths = {p["price"]: p for p in result["expiry_comparison"]}
    assert paths[0]["vs_sale_before_costs"] == -1200
    assert paths[0]["vs_hold_if_lower_filled"] == 1700
    assert paths[25]["vs_hold_if_lower_filled"] == -300
    assert paths[40]["vs_hold"] == -200
    assert paths[40]["vs_hold_if_lower_filled"] == 0
    assert paths[50]["vs_hold_if_lower_filled"] == 200
    assert paths[50]["vs_hold_same_topup_if_feasible"] == -200


@pytest.mark.parametrize(
    "settings,entry,reason",
    [
        ({"exit": "exercise"}, {}, "no_new_cash_after_reserves"),
        ({"remaining_premium_budget": 1199}, {}, "premium_budget_exceeded"),
        ({"contracts": 2}, {}, "insufficient_unencumbered_noncore_shares"),
        ({"call": "DEMO270319C25000.US"}, {}, "outside_one_year_window"),
        ({"call": "DEMO271217C36000.US"}, {}, "not_itm_or_delta_too_low"),
        ({"entry_limit": 34}, {}, "price_above_trigger"),
        ({}, {"replaceable_shares": 99}, "insufficient_unencumbered_noncore_shares"),
        ({}, {"quality_confirmed": False}, "quality_confirmed_required"),
        ({}, {"quotes_verified": False}, "quotes_verified_required"),
        ({}, {"risk_review_passed": False}, "risk_review_passed_required"),
        ({}, {"market_limit": 0.65}, "market_limit"),
        ({}, {"other_in_sector": 5000}, "sector_limit"),
        ({}, {"shares": 130}, "issuer_limit"),
        ({}, {"call_bid": 9}, "spread_too_wide"),
        ({}, {"delta": 0.35}, "not_itm_or_delta_too_low"),
    ],
)
def test_blocked_entry_does_not_fund_a_topup(plan, settings, entry, reason):
    plan.update(settings)
    plan["entry"].update(entry)
    result = evaluate(plan)
    assert reason in result["reasons"]
    assert result["cash_after_reserves_if_filled"] == 0
    assert result["lower_review"] is None


def test_cash_only_account(plan):
    plan["entry"].update(shares=0, replaceable_shares=0)
    result = evaluate(plan)
    assert result["net_release_if_filled"] is None
    assert result["sale_proceeds_if_filled"] is None
    assert result["expiry_comparison"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"status": "model_disagreement"},
        {"independent_pricing_families": ["earnings", "earnings"]},
        {"action": "HOLD"},
        {"independent_pricing_families": "cash_flow"},
        {"current_price": 34.90, "valuation_range": {"valuation_lower": 35}},
        {"data_quality_clean": False},
        {"valuation_range": {}},
        {"continuity": {"state": "review_due"}},
        {"price_date": "2026-12-17"},
        {"symbol": "OTHER.US"},
        {"valuation_review": {"issuer_check": {"matched": False}}},
    ],
)
def test_valuation_is_required_even_at_a_discount(plan, change):
    report = valuation(plan["entry"])
    report["watchlist_assessments"][0].update(change)
    assert evaluate(plan, report)["status"] == "blocked"


def test_fresh_risk_and_balance_reviews_required(plan):
    first, second = valuation(plan["entry"]), valuation(plan["lower"])
    r = evaluate(plan, first, second)
    assert r["status"] == "review_only"
    assert r["lower_review"]["max_whole_shares"] == 0
    plan["lower"]["fills_and_balance_verified"] = True
    assert evaluate(plan, first)["lower_review"]["max_whole_shares"] == 0
    assert evaluate(plan, first, first)["lower_review"]["max_whole_shares"] == 0
    assert evaluate(plan, first, second)["lower_review"]["max_whole_shares"] == 20
    second["watchlist_assessments"][0]["valuation_range"]["valuation_lower"] = 25
    assert evaluate(plan, first, second)["lower_review"]["max_whole_shares"] == 0


@pytest.mark.parametrize(
    "changes,qty",
    [
        ({"tranche_budget": 5000}, 20),  # Pre-set budget remains binding
        ({"free_cash": 6100}, 3),
        ({"settled_unspent": 80}, 2),
        ({"settled_unspent": 2301}, 0),
        ({"costs": 0.01}, 19),
        ({"stock_price": 31}, 0),
        ({"quality_confirmed": False}, 0),
        ({"market_limit": 0.65}, 0),
        ({"other_in_sector": 5200}, 1),
    ],
)
def test_lower_constraints_are_independent(plan, changes, qty):
    plan["lower"].update(changes)
    assert evaluate(plan)["lower_review"]["max_whole_shares"] == qty


def test_cash_floor_and_costs_are_not_counted_twice(plan):
    plan["entry"].update(free_cash=5000, costs=10.35)
    result = evaluate(plan)
    assert result["net_release_if_filled"] == Decimal("2289.65")
    assert result["cash_after_reserves_if_filled"] == Decimal("1289.65")


@pytest.mark.parametrize(
    "bad",
    [
        {"multiplier": 10},
        {"contracts": 0.5},
        {"call": "OTHER271217C25000.US"},
        {"call": "DEMO271217P25000.US"},
        {"min_delta": "nan"},
        {"lower_limit": 35},
        {"remaining_premium_budget": -1},
    ],
)
def test_invalid_contract_or_budget(plan, bad):
    plan.update(bad)
    with pytest.raises(ValueError):
        evaluate(plan)


@pytest.mark.parametrize("day", ["2026-12-18", "2027-12-17"])
def test_lower_must_be_after_entry_and_before_expiry(plan, day):
    plan["lower"]["price_date"] = day
    with pytest.raises(ValueError):
        evaluate(plan)


def test_stressed_cap_and_preexisting_shortfall(plan):
    plan["planned_topup"] = 5000
    plan["lower"]["tranche_budget"] = 5000
    result = evaluate(plan)
    assert result["funding_gap_before"] == 2000
    assert result["lower_review"]["max_whole_shares"] == 27


@pytest.mark.parametrize(
    "stamp",
    ["2026-12-18T15:45:01-05:00", "2026-12-18T09:00:00", "2027-02-01T08:00:00-05:00"],
)
def test_publication_time_precedes_decision(plan, stamp):
    report = valuation(plan["entry"])
    report.update(date=stamp[:10], assessment_date=stamp)
    assert "valuation_unavailable_at_decision" in evaluate(plan, report)["reasons"]


def test_both_stages_use_information_dates(plan):
    first, second = valuation(plan["entry"]), valuation(plan["lower"])
    plan["lower"]["fills_and_balance_verified"] = True
    second.update(date="2027-03-01", assessment_date="2027-03-01T09:00:00-05:00")
    assert evaluate(plan, first, second)["lower_review"]["max_whole_shares"] == 0


def test_real_review_rejects_stale_decision_and_accepts_utc(plan):
    first = valuation(plan["entry"])
    first["assessment_date"] = "2026-12-18T20:45:00Z"
    assert evaluate(plan, first)["status"] == "review_only"
    plan["entry"]["decision_at"] = "2026-12-21T10:10:00-05:00"
    assert evaluate(plan, first)["status"] == "blocked"


def test_reserved_cash_produces_an_actual_shortfall(plan):
    plan["entry"]["free_cash"] = 6000
    plan["lower"]["free_cash"] = 8300
    result = evaluate(plan)
    assert result["funding_gap_before"] == 600
    assert not result["existing_cash_covers_plan"]
    assert "vs_hold_same_topup_if_feasible" not in result["expiry_comparison"][-1]
    assert result["lower_review"]["outlay"] == 600


@pytest.mark.parametrize("stage", ["entry", "lower"])
@pytest.mark.parametrize(
    "field", ["pending_shares", "other_cash_reserve", "cash_and_positions_verified"]
)
def test_real_review_requires_explicit_account_checks(plan, stage, field):
    plan["lower"]["fills_and_balance_verified"] = True
    del plan[stage][field]
    r = evaluate(plan, valuation(plan["entry"]), valuation(plan["lower"]))
    review = r if stage == "entry" else r["lower_review"]
    assert review["status"] == "blocked"
    assert "unverified_cash_or_positions" in review["reasons"]


def test_old_illustrations_do_not_imply_a_verified_account(plan):
    for s in (plan["entry"], plan["lower"]):
        for field in (
            "pending_shares",
            "other_cash_reserve",
            "cash_and_positions_verified",
        ):
            del s[field]
    assert evaluate(plan)["lower_review"]["status"] == "illustration"
    assert evaluate(plan, valuation(plan["entry"]))["status"] == "blocked"
    plan["entry"]["cash_and_positions_verified"] = False
    assert evaluate(plan)["status"] == "blocked"
